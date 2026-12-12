# Batch 23 — Queue Floor, Scan/Scout Waste, Extended mypy Supply, Hot Re-probe Decay, Sharded Baseline, Job Pruning

## Live diagnostics baseline (origin `94043f65a1`, Dec 12, 2026 10:47 AM Bogota)
- **Host:** supervisor up since 9:30 AM Bogota (pid 19388, cycle 12, health ok, Ollama up). Batch 22 pulled unattended; first live keep at 9:23 AM (`611317c364`, `type_attr_defined_flywheel_run`).
- **Learning (`learning_summary.json`, 10:46 AM):** 17 kept / 1,171 real graded attempts (1.45 %), 0.188 keeps per GPU hour over 90.3 GPU hours, revert rate 43.9 %, 276 regressions caught. Last 24 h: 1 / 30.
- **By route:** type_check 5/65 (7.7 %, best), test_import 7/298, lint 2/80, frame 1/166, import_error 1/4, test_growth 1/7, sbfl 0/495 (retired), variant 0/40, test_import_assign 0/16.
- **Memory A/B:** mem 3/68 (4.4 %) vs ctl 2/81 (2.5 %), P(mem better) = 0.735.
- **Temperature (lifetime):** T=0.0 15/588 (2.55 %) vs T=0.7 1/415 (0.24 %).
- **Queue:** 131 open, **0 selectable**, 0 runnable under budget (58 exhausted, 72 route_retired, 1 abort_backoff), `next_retry` 2026-12-11 4:59 PM Bogota (already past). Supply: last run added 2 (variant) of 32 candidates.
- **Pass (10:39 AM):** 402 s, of which a 240 s scouts shard (16 files) that ended at its timeout with 0 failing / 0 added.
- **Gate:** 10:32 AM attempt 824 s, baseline 603.7 s = `gate_aborted: baseline timeout` (`file_miss`); full baseline median 220 s.
- **Jobs:** 92 pending (53 `medic_hb_*`, 39 `gem_energy_publish_*` since 2026-10-12); nothing drains FAST jobs since batch 11.

## Root causes
1. **Queue starvation.** (a) Due goals were only readmitted when the queue was already empty (next_real, refill rung 2) — with `ETHER_REAL_PER_TICK=2` and 2 selectable at pass start, nothing ever asked; the report then showed a past `next_retry`. (b) `_blocked` checked "exhausted" before "route_retired", so retired sbfl goals with spent tries were reported as exhausted and `readmit` spent their rounds on goals that can never run. (c) The supply kept its 30 min cadence and 6-goal cap while 0 goals were selectable; the 8 core mypy codes leave only ~21 goals on the whole repo.
2. **Temperature.** Not a live burn: the batch 12b policy has held T>0 to **2 of 221** graded attempts since Dec 8 9:18 AM Bogota (git history of `by_temp`); 413 of the 415 hot attempts are Dec 7-8 history. What is left: a fixed 1-per-100 re-probe that each also draws swarm candidates at 0.7, and a lifetime-only report.
3. **603 s baseline timeout.** The per-file cache serves only cached all-pass files; everything else runs as ONE pytest whose timeout is capped at 600 s (`ETHER_GATE_TIMEOUT_MAX_S`). A suite measured above the cap can never finish in one run — every retry aborts again at 600 s (x1.5 per abort is capped too) until trimming drops guard files — and all finished files are lost each time.
4. **Scan / scout waste.** Scan shards run under the SBFL tracer although sbfl is retired (spectra feed nothing), and the scouts shard ran every 600 s although every shard came back dry: ~60 % of each pass.
5. **Job backlog.** Heartbeat jobs from the outside medic and daily publish jobs pile up in `artifacts/jobs/pending`; no worker runs FAST jobs under the single-writer supervisor.

## Changes (each behind an off-switch in `docs/FLAGS.md`, enabled in `config/host_defaults.json`)
- **`ETHER_QUEUE_FLOOR`** (`goal_source`, `refill`, `goal_supply`): retired routes are checked before exhausted; readmit skips retired-route goals; `refill.keep_floor` readmits due goals on every pass (cooldown kept, no extra rounds) and, while selectable < `ETHER_QUEUE_FLOOR_N` (4), runs `goal_supply.starve` (no 30 min cadence, up to 12 goals, at most every 600 s). `why_blocked` adds `exhausted_detail` (due / cooling / final) and reports `next_retry` only in the future; host_main.json and learning_summary carry it.
- **`ETHER_TYPE_CODES_EXT`** (`type_goals`): union-attr, arg-type, assignment, dict-item, list-item, no-redef become goals (core codes offered first). Hardening: the target check now always looks for the goal's OWN code (before, a code later dropped from `codes()` would have read as fixed).
- **`ETHER_SCAN_FAST`**: scan shards skip the SBFL tracer while sbfl is retired. **`ETHER_SCOUT_BACKOFF`**: each dry scouts shard doubles the cooldown (600 s -> max 4 h); a find resets it.
- **`ETHER_TEMP_REPROBE_DECAY`** + **`ETHER_TEMP_HOT_MAX`=0.3**: each hot miss since the last hot keep doubles the re-probe interval (100 -> 1,600 graded); any policy-allowed hot call or swarm candidate runs at T <= 0.3. learn_stats adds `by_temp_7d`.
- **`ETHER_BASELINE_SHARD`** (`gate_stages`): uncached baseline files run in shards of ~180 measured seconds (a slower file runs alone), each with its own measured timeout; every finished shard's all-pass files go into the per-file cache at once (checkpoint). An unfinished shard is still a baseline abort — no comparison, no keep — so the gate is unchanged; separate processes can only make the after-run stricter.
- **`ETHER_JOBS_PRUNE`** (`core/agent/jobs_prune.py`, host_main after live_drain): pending `medic_hb_*` jobs are closed as answered while the host reports alive; older `gem_energy_publish_*` jobs are closed as superseded (newest stays). Jobs are moved to `artifacts/jobs/done` with a report; nothing is run or deleted; LIVE jobs untouched. No spawn, so no window.

## Measured (offline replay, `scripts/batch23_replay.py` -> `docs/results/batch23/replay.json`)
| item | before | after |
|---|---|---|
| queue reconstruction (20 retired sbfl + 6 due / 6 cooling / 6 final) | selectable 0, 38 "exhausted", next_retry in the past | 20 route_retired, exhausted 6/6/6 due/cooling/final, next_retry in the future; eager readmit -> **6 selectable**, 0 rounds spent on retired goals |
| mypy goal pool on this checkout | 21 goals (8 core codes) | **72 goals (x3.43)**: arg-type 19, union-attr 15, assignment 11, no-redef 3, dict-item 2, list-item 1 |
| scouts shard time per day (live cadence, all shards dry) | 115 shards, 7.67 h | 9 shards, 0.60 h (**7.07 pass hours per day freed**) |
| scan shard (16 files, box) | 7.2 s with the tracer | 5.4 s without (1.33x; the host's 240 s timeouts are Windows sandbox + jail time on top) |
| hot attempts per 1,000 graded (live counts) | 9.8 | **0.6** (~521 GPU s saved per 1,000 graded at 56.6 s) |
| baseline, 50 files x 12.41 s = 624 s vs 600 s cap | 3 tries, 3 aborts at 600 s each (1,800 s, no baseline) | 1 try, 4 shards, 636.5 s, **complete baseline** |

## Verification
- `tests/test_batch23.py`: 19 tests (queue floor x5, scan/scouts x3, mypy codes x3, temperature x3, sharded baseline x3, jobs x1, docs/defaults x1).
- Full suite in /workspace/ether-venv + `scripts/known_failures.py`: see the batch commit message (0 new failures beyond the 68 tracked).
- Ruff E/F (E501 aside, as in the base files): 0 new findings in the changed files.

## Next (batch 24)
1. Live check of the floor: selectable >= 4 at every pass start, starvation supply adds, type_check share with 72 goals.
2. Spec-drift triage of the 61 test-body assertion failures (real targets for test_import / frame).
3. CPU/GPU overlap (prompt, retrieval, target-stage setup while the model runs).
4. Cacheable script-run / glob tests (the "uncertain" files the per-file cache always reruns).
5. Variant route 0/40: retire or re-aim; test_growth (1/7, best rate) candidate expansion.
6. Boot without logon (needs a one-time owner-approved setup on the PC).
