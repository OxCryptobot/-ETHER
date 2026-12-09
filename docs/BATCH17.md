# Batch 17: lazy baseline, code-only cache key, live gate telemetry

Built on origin/main 47fd6a2616 (batch 16 + three host commits). The doctrine is unchanged:

* host_main.py is the single writer under host_supervisor.
* The honest gate is a tool edit, the target test passing, and 0 regressions. Reward is 0/1.
* GTX 1650 + qwen3.5:4b, one model call at a time.
* Every child process stays windowless (core/winhide.py). Batch 17 adds no new subprocess call sites outside
  the existing git runner in gate_stages (same pattern as batch 16).

## What the live data said after batch 16 (artifacts/learning_summary.json on origin, 47fd6a2616)

The host pulled batch 16 by itself (host commits e7f3f1d6bb, 31484e77e5, 47fd6a2616 descend from fe678c6a13;
supervisor health ok, pull_failures 0, no canary revert). 12 attempts ran on batch 16 code (18:11-19:23 UTC):

| outcome | rows | secs |
|---|---|---|
| tests failed, rejected at the target stage | 7 | 111-415 (median 397) |
| no edit / no function / structure blocked | 3 | 229-461 |
| already present | 1 | 345.5 |
| regression (full stage, after the bounded retry) | 1 | 440 |

* **baseline_cache was "stored" on all 12 and "hit" on none.**
* The staged gate works as designed (7 target rejects, regressions_unknown kept out of route rates), but the
  attempt time did not fall: every attempt still paid a full guard-suite baseline BEFORE the model call, and
  10 of the 12 never needed it (their edit never reached a regression check).
* One regression retry ran (the 19:23 row); it regressed again. One data point; nothing to conclude yet.

How much a baseline costs on the 1650: the 14 recorded "already present" rows are a baseline and nothing else
(no model call, no gate). Their median is **126.8 s** (p25 108 s, p75 157 s, max 381 s). That is live data.

Why the cache never hit: the tree key used HEAD's tree id, and HEAD's tree includes artifacts/. The host
commits artifacts every cycle (about every 30 min), so a cached baseline could not outlive the next host commit,
whatever the 6 h TTL said. (On these 12 rows the code also changed when batch 16 landed, so a few misses were
genuine.)

## Changes

### 1. Lazy baseline: core/agent/gate_stages.py LazyBaseline + lazy_gate(); ETHER_LAZY_BASELINE=1

The baseline is the pre-edit guard-suite run. It is only needed to count regressions. Now, for fix_test goals on
the staged gate (ETHER_GATE_STAGED=1, a target node id, a suite narrower than "tests"):

1. The model is asked first. The edit goes through the existing cheap checks (extract, dedup, apply, pregate,
   LSP, structure).
2. Stage "target" runs on the edited code: the target node and its open siblings. It needs no baseline. A
   failure rejects at once, as in batch 16 ("tests failed", regressions_unknown).
3. Only when the target stage passes is the baseline computed, **on the pre-edit code**: LazyBaseline puts the
   exact original bytes of the edited file back (snapshot taken right before apply_edit), runs (or reuses from
   the cache) the guard-suite baseline, then puts the edited bytes back. It runs at most once per attempt.
4. Then the batch 16 gate continues unchanged: core stage, then the full guard suite in one process. **A keep
   still needs target pass + siblings pass + 0 regressions against that pre-edit baseline.**

Kept exactly as before, only later:

* "Already present" (the target passes before the edit) is still read from the same full baseline. It is now
  found after the model call, when the target stage passes; the edit is reverted and the goal marked done.
* A baseline abort (timeout, sandbox error, no results) still calls mark_abort (backoff + longer timeout +
  trimmed suite next time) and is never graded. The edit is reverted.
* A goal with a baseline abort on record (aborts_of > 0) stays eager, so its backoff and longer timeout apply
  before a model call is spent.

Soundness details:

* The gate sandbox re-copies a file only when (size, mtime_ns) changed. Every lazy write goes through
  _write_distinct(), which moves the mtime even inside one coarse clock tick and drops the .pyc, so the baseline
  can never see the edited code (and the after-run never sees the original).
* The duplicate-edit hash (sampling.file_hash) and the swarm screen used the baseline status only as a "the code
  changed elsewhere" signal; in lazy mode they get the pre-edit code tree key instead ({"@tree": key}).
* test_a_regression_is_caught_because_the_baseline_saw_the_original_code runs real pytest: an edit that passes
  its target but breaks another test is rejected as "regression". If the baseline had run on the edited code,
  that test would have failed there too and the edit would have been kept.

Trade-offs, stated plainly:

* A baseline abort is now found after one model call (about 80 s) when the target passes. Baseline aborts are
  rare since the batch 10 / 12 timeout work (19 since Dec 1).
* An already-present goal now costs a model call. 14 of 1,168 recorded rows.
* If the model's edit breaks an already-passing target, the target stage rejects it as "tests failed" instead of
  "already present"; the goal stays open until its tries run out or the next scan drops it.
* _attempt_multi (ETHER_MULTI_EDIT) stays eager.

### 2. Code-only cache key: gate_stages.tree_key(); ETHER_BASELINE_CODE_KEY=1

The key now hashes git ls-tree -r of HEAD without artifacts/ and memory/ (ls-tree takes no exclude pathspecs, so
the top-level entries are listed explicitly), plus the uncommitted diff and untracked files as before (those
already excluded host telemetry). ETHER_BASELINE_CODE_KEY=0 restores the batch 16 key.

### 3. Per-phase seconds and a live gate block in learning_summary.json

* Every real attempt now records t_model_s (model calls), t_baseline_s (baseline, eager or lazy, only when it
  ran) and t_gate_s (gate runs, including a lazy baseline) in its trajectory row and in the published "recent"
  rows. The next replay can measure where the time went instead of estimating it.
* learning_summary.json gets a "gate" block (counts and medians only): rows since batch 16, baseline_cache
  outcomes (lazy_skip / hit / stored / miss / off), reject stages, regression-retry outcomes (n, kept,
  still_regression, other), kept, median secs, and per-phase medians plus the number of baseline runs. "last"
  holds the 8 newest rows in compact form (time, note, secs, t_baseline_s, t_model_s, t_gate_s, stage, cache).
  The "recent" list stays capped by the existing 16 KB budget.

### 4. git_push.json refused_code lists only paths that differ from HEAD

Live git_push.json listed 20 refused code paths every pass. They are the files in sota.json "files", and most
are untouched; the guard refused them correctly but the report looked like 20 leaked edits.
scripts/origin_publish.py refused_changed() keeps only the refused paths that git status shows as modified or
untracked, and refused_unchanged counts the rest. On a git error every refused path is still reported, so a
real leak is never hidden. What gets published is unchanged.

## Measurement: scripts/lazy_baseline_replay.py (ESTIMATES from recorded data)

Rows: every learning_summary "recent" row ever committed to origin, de-duplicated by ts: 1,168 rows, 1,147
with an outcome (tests/fixtures/batch17/rows.json). Cost model, from the same data: baseline = 126.8 s (median
of the already-present rows, live), model call = median(no function) - baseline = 79.7 s. Classification is
conservative: every "regression" row still pays the baseline, although some pre-batch-16 regression rows failed
their own target and would now stop at the target stage.

| | before | after (estimate) |
|---|---|---|
| all 1,147 rows: baseline runs | 1,147 | 508 |
| all rows: hours | 95.6 | 78.4 (-17.2 h) |
| all rows: secs per attempt | 300.0 | 246.2 (x1.22 attempts per day) |
| batch 16 rows only (12): baseline runs | 12 | 2 |
| batch 16 rows only: secs per attempt | 334.1 | 236.4 (x1.41 attempts per day) |

The per-row "before" here is the recorded secs; the batch 16 rows are live. The "after" is the estimate.
Sensitivity: with the baseline at its p25 / p75 (108 / 157 s) the all-rows saving is about 14.1 / 21.9 h.

Cache key (python scripts/lazy_baseline_replay.py --git-cache; origin's commit at each row's time stands in for
the host HEAD): of 502 same-goal attempt pairs inside the 6 h TTL, 458 ran on unchanged code, and the batch 16
key would have missed **242** of those because a host artifacts commit changed HEAD's tree in between. With
the lazy baseline, the cache only matters for attempts whose edit passes the target stage, so the hours gained
there are small; the fix makes the 6 h TTL mean what it says.

What batch 17 cannot measure yet: the live keep rate of the regression retry (1 retry so far) and the real
target-stage time on the 1650. Both now come from the "gate" block on the next host summaries.

## Tests

* tests/test_batch17_lazy.py, 15 tests: target reject never runs the baseline (real pytest); a good edit is
  kept against a pre-edit baseline; a regression is caught because the baseline saw the original code; already
  present is still found; a lazy baseline timeout aborts, reverts, records the abort and makes the goal eager;
  where lazy applies; the off switch runs the baseline before the model; exact-bytes restore (CRLF) + mtime move
  + one run per attempt; the mtime guard; the cache key survives telemetry commits but not code commits (and the
  old key with the flag off); gate_metrics; published phase fields; refused_changed; the replay on the recorded
  fixture; docs + flags.
* Five older tests assert the eager contract "a baseline timeout aborts without a model call" (or count the
  first pytest call before the model). They now pin ETHER_LAZY_BASELINE=0, which keeps that contract tested on
  the eager path; the lazy counterparts are in test_batch17_lazy.py:
  test_batch9_sandbox.py (2), test_batch10_queue.py (1), test_batch12_host.py (1), test_batch13_attempt_tree.py (1).

## Remaining gaps (ranked)

1. **Model quality**: 270 regressions and 163 tests-failed rows are model-bound. Next: the regression retry's keep
   rate from the new "gate" block; feed sbfl suspects with stable ranking (sbfl route: 472 attempts, 0 kept).
2. **sbfl route yields nothing** (472 attempts, 0 kept; test_import 264 attempts, 7 kept). Route budget should
   follow kept-per-hour, not just regressions.
3. **Broken-syntax replies** ("was never closed", about 70 rows): most look like replies cut by the reply cap; a
   repair pass or a cap raise on retry.
4. **68 known failures in the full suite** (same 68 before and after this batch): a quarantine list with honest
   handling.
5. **Cold full-suite runtime** on the 1650 for slow topology files; per-file timing is now recorded host-side, and
   t_gate_s will show what the full stage costs.
6. **Already-present goals** should be pruned by the scanner instead of by an attempt.
