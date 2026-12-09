# Batch 18: unstarve the queue, repair cut-off replies, prune resolved goals

All numbers below are **estimates from recorded host data** (tests/fixtures/batch18/rows.json: 1,173 published
trajectory rows, 2026-11-19 → 2026-12-09) plus a box scan of origin at d8f6a49371, unless marked *measured*. The
honest gate is unchanged: a tool edit, target test passes, 0 regressions, reward 0/1. Nothing here grades, keeps or
rewards an attempt.

## Live state (before batch 18)

- At batch 18's first fetch the host had not pulled d8f6a49371 (batch 17) yet. It pulled it shortly after (host commit cb3fb01d9d, 2026-12-09 15:40 COT); the learning_summary "gate" block has data from then on, and batch 18 (9446b45a72) reached the host at 16:23 COT (supervisor cycle 24, canary 122/122).
- real_queue: 68 open, **4 selectable, 64 blocked route_throttled**, 5 done. Last 24 h: 28 attempts, 0 kept.

## 1. Budgeted route shares (ETHER_ROUTE_SHARE, host on)

The batch 12/14 rule cut a route to one probe per 25 attempts once it had ≥250 graded attempts with 0 kept (40 for
frame, 7 for test_import_assign), plus a 60-attempt cool-off. Live, that left 4 lint goals runnable out of 68.

core/agent/route_share.py replaces it (when on) with a budget:

- per route: decayed attempts / keeps (half-life ETHER_ROUTE_HALF_LIFE graded attempts),
- posterior keep rate p = (kept + a0) / (n + ETHER_ROUTE_PRIOR_N), with an optimistic prior: a0 = PRIOR_N ×
  min(0.5, ETHER_ROUTE_PRIOR_MULT × pooled rate), so a new or rarely tried route starts above the pool,
- keeps per GPU hour = p × 3600 / median secs of the route's last 50 attempts,
- target share = floor (ETHER_ROUTE_MIN_SHARE, at most half the budget in total) + the rest ∝ keeps/hour,
- a route is throttled only while its share of the last ETHER_ROUTE_SHARE_WINDOW graded attempts is above its
  target, computed over the routes that still have a goal runnable for every other reason. Never all routes.

scripts/route_share_replay.py (old rule re-implemented, same rows, same open goals):

| | old rule (live) | new |
|---|---|---|
| runnable goals now | 4 (lint only) | 36 (test_import over its share right now) |
| routes with budget | lint (+1 probe/25) | lint 0.42, sbfl 0.08, test_import 0.25, assign 0.25 |
| expected keeps/GPU h, steady split | 0.110 (replay snapshot) | 0.251 |
| expected keeps after 25 / 50 / 100 attempts (supply-capped: 53 goals × 3 tries) | 0.46 / 0.71 / 1.21 | 0.50 / 0.86 / 1.34 |

The old live split scores 0.34 keeps/h on paper because lint has the highest rate, but it covers 4 goals and runs dry;
over the full supply both rules end at the same 1.52 expected keeps in ~14 GPU h. The gain is ordering (+22% keeps
after 50 attempts), not more total keeps: **goal supply is the binding limit**.

## 2. Cut-off / broken replies (ETHER_REPLY_REPAIR, ETHER_REPLY_RETRY)

Recorded: 73 "no edit: syntax" rows (unexpected indent 20, never closed 20, paren mismatch 16, unterminated triple
quote 10, expected indented block 4, unterminated string 3) and 84 "no function" rows. Reply text and Ollama's stop
reason were never published, so the cause (num_predict) cannot be proven from the record; ~37 of the 73 look like a
cut-off. From now on scripts/live_edit_tx._ask records done_reason / eval_count and the trace carries
reply_truncated.

- Deterministic repair (core/agent/reply_repair.py), sota attempt path only: close open brackets / strings, drop a
  cut-off last line or two, span re-alignment (tabs, first line only, stray indent, whole block), function reply
  up to the end of the reply. A repaired function must parse to exactly one def with the target's name; a repaired
  window must compile into the file with the target intact. Then every pre-gate and the unchanged gate.
- One retry with num_predict × ETHER_REPLY_RETRY_MULT (max ETHER_REPLY_RETRY_MAX) when the reply was cut (stop
  reason "length") or began the function but did not parse and no repair fixed it. Still one model call at a time.

scripts/reply_repair_bench.py (*measured* on synthetic breaks of real repo windows/functions, classes weighted by
the recorded counts; before = 0 applicable by construction):

| class | span windows applicable after | function replies applicable after |
|---|---|---|
| unexpected indent | 128/147 (127 exact) | n/a |
| never closed | 164/201 | 70/100 |
| paren mismatch | 9/153 | 8/100 |
| unterminated triple | 29/29 | 67/67 |
| expected block | 27/38 | 21/46 |
| unterminated string | 30/32 | 40/43 |
| **weighted** | **0.69 → ~50 of the 73 recorded rows** (estimate) | 0.56 |

Run: python scripts/reply_repair_bench.py --n 600 (seed 18); output kept in tests/fixtures/batch18/reply_repair_bench.json.

"Applicable" means the gate would run it; a cut-off reply loses its tail, so most of these are different edits that
the gate must still judge. Expect few extra keeps from them; their value is that the attempt is graded instead of
wasted. Paren mismatches are left to the retry.

## 3. Retry / reply telemetry

outcome rows carry reply_truncated, reply_repair, reply_retry; learning_summary "gate" gets a "replies" block
(stop known, truncated, repairs by kind, repaired reached gate / kept, retried / kept / still unparsed). The batch 17
regression-retry block already reports n / kept / still_regression.

## 4. Resolved goals leave without a model call (ETHER_PRUNE_RESOLVED)

Recorded: 15 "already present" attempts, 2,728 s in total (median 128 s), each a baseline (and since batch 17 a model
call) on a goal some other change had fixed. goal_source.prune_resolved runs every ETHER_PRUNE_EVERY_S: ONE pytest
run of every open fix_test node id plus the lint check of open lint goals; passing goals leave the index the way
scan() drops them. Infra failure (timeout, sandbox error, no results) drops nothing. *Measured* on the box scan of
origin: 49 nodes in 6.2 s, 1 stale lint goal dropped (repo_fail._fixture_stamp: the F821 it targets is gone).

Lint goals now run the lint check before the guard-suite baseline (a recorded case paid 345 s of baseline first).

## Not done

- Item 5 (quarantine of the 68 known failures) was not started.

## Off-switches

See docs/FLAGS.md "Batch 18". ETHER_ROUTE_SHARE=0 restores the batch 12/14 throttle exactly; ETHER_REPLY_REPAIR=0,
ETHER_REPLY_RETRY=0, ETHER_PRUNE_RESOLVED=0 switch the others off.
