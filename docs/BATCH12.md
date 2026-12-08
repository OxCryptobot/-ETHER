# Batch 12: stop the bleed (2026-12-06)

Branch `ether-batch12` on origin `main` `c086e2f35e` (batch 11 merged as `c65d70edfe`). Single writer
(`scripts/host_main.py` under `scripts/host_supervisor.py`), honest gate unchanged (tool edit + target test +
0 regressions, reward 0/1), GTX 1650 + qwen3.5:4b, one model call at a time. Updates arrive by `git pull`.

## Why (live evidence, origin artifacts read 2026-12-06 12:26 PM Bogota)

| # | Gap | Evidence | Code |
|---|-----|----------|------|
| 1 | Bandit blind to regressions | fix_test `no_context` 5/251 passes, **483 regressed tests**, still `p_best` 0.757 in `repair_logic\|complex`; reward 0/1 only, regressions never reached the posterior | `core/agent/bandit.py` `update`, `outcome.record` |
| 2 | Dead route kept its budget | `by_via`: sbfl **0 kept / 274**, test_import 6 / 172 (all keeps) | `core/agent/goal_source.py` `_blocked` |
| 3 | Filler in SOTA state | `sota.json`: 76 of 101 kept ids are `describe_*` (constant tests) | `core/agent/sota.py` `generate` |
| 4 | Autopilot judged 0 against 0 | `baseline_kpgh` 0.0 -> promote; "confirm" 0.0 vs 0.0 after 19.8 GPU-hours with 0 keeps | `scripts/autopilot.py` |
| 5 | Exemplars never shown | library 9, shown 0 (only the opt-in `exemplar` arm could show one) | `core/agent/exemplars.py`, `goal_source.build_prompt` |
| 6 | Pass killed at 1800 s | `host_main.json` stale since Dec 3 7:35 PM; attempts 280-420 s; gate timeout 491 -> 782 s (a timeout raised secs/file up to 2.5x); aborts: baseline timeout 12, no test results 10 | `goal_source.record_timing`, `sota.run`, `host_main._tick` |

## Fixes

1. **Regression-aware bandit.** A failed pull that regressed tests adds `ETHER_BANDIT_REG_PENALTY` (host 1.0)
   extra Beta failures; the cell keeps `reg` / `reg_pulls`. An arm whose regressed tests outnumber its pulls
   (n >= 20) is **demoted**: not offered in that bucket while another arm is. The live state is backfilled once
   from `trajectories.jsonl` (`reg_backfill: 1`), so `no_context` (≈470 regressed tests in 238 pulls) drops out on
   the first pass. `learning_summary.json` `bandit` shows `regressions`, `reg_pulls`, `demoted`, and `p_best` over
   what the selector can actually pick. Reward is still 0/1.
2. **Route throttle.** A route (`via`) with >= `ETHER_ROUTE_CAP_N` (250) graded attempts and 0 kept is
   `route_throttled`: one probe per `ETHER_ROUTE_PROBE_EVERY` (25) graded attempts elsewhere; one keep lifts it.
   Its slots go to the other sources (scouts' round robin is test_import-first). Both keys are in
   `config/host_defaults.json`; `real_queue.throttled_routes` reports it.
3. **No describe_* filler.** With `ETHER_SOTA_DESCRIBE=0` (host default) `generate`, `seed_depth` and the lost-kept
   requeue never produce `describe_*`, even if `ETHER_SOTA_LEGACY=1` is set (the goal-quality guard already kept
   legacy off on the host; this closes the last door). `sota.json` keeps its history and adds `filler_retired` and
   `goals_real`, so the 76 legacy ids are reported apart from real keeps.
4. **Autopilot needs a real baseline.** Promote only with >= 3 phase-A GPU-hours **and** >= 1 keep
   (`baseline_kpgh > 0`); confirm only with >= 1 phase-B keep and kpgh within 10 % of baseline. Phase B with
   `baseline_kpgh <= 0` rolls back on the next pass (`why: no_baseline`, the live state); phase B with 0 keeps after
   3 GPU-hours rolls back, judged or not (`why: zero_keeps`). Rollback = `ETHER_SWARM=record` + 7-day cooldown.
5. **Exemplars shown.** `ETHER_EXEMPLAR_SHOW=1` (host) puts up to `ETHER_EXEMPLAR_K` (2) gate-kept diffs into every
   fix_test prompt, inside the char budget (the code context keeps its room), with the batch 7 anti-leak rules (never
   the goal's own id / test / function). `ETHER_EXEMPLARS=record` (host) keeps the library growing.
6. **Pass budget.** `host_main._tick` starts a clock (`core/agent/pass_budget.py`). `sota.run` starts an attempt only
   if `ETHER_PASS_BUDGET_S` (0.8 x 1800 = 1440 s) minus elapsed covers the p75 of the last 20 attempts plus a
   180 s reserve; a scan shard runs only if an attempt still fits after it. Test runs are clipped to the time left;
   a clipped timeout is not a speed sample and not a goal abort. A timeout raises secs/file by at most 10 %
   (`ETHER_TIMING_TIMEOUT_STEP`, host 1.1), the gate timeout cap is 600 s (host), a goal parks after 3 baseline
   aborts (host `ETHER_ABORT_MAX=3`), and a test file with 3 timeouts / empty baselines over >= 2 goals is
   **quarantined** for 3 days (`file_quarantined`, `real_queue.quarantined_files`). `host_main.json` adds `pass_secs`.
   **Breadcrumbs:** every stage of the pass (start, selfcheck, publish, runner, ollama_attach, live_drain, autopilot,
   refill, queue, sota, ...) is written to the local `artifacts/host_pass.json`; when the supervisor kills or loses a
   pass it copies `stage`, `stage_elapsed_s` and `stages` into the published `supervisor.json` `last.pass`. The first
   pass after the Dec 6 12:06 PM restart was killed again at 1800.1 s with no clue where; the next one will say.

Code defaults keep batch 11 behaviour where an old test pins it (penalty 0, timing step off, cap 900, abort max 6,
describe seeding under legacy);
the host gets the batch 12 values from `config/host_defaults.json` (owner env still wins). All flags: `docs/FLAGS.md`.

## Metric targets (24 h after the host runs this code; `learning_summary.json` `metrics.last_24h`)

| Metric | Now | Target |
|--------|-----|--------|
| kept / attempt | 1.5 % cumulative (8/535), **0 % since Dec 1** | **> 2.6 %** |
| revert rate | 37 % (0.3738) | **< 15 %** |
| passes killed at 1800 s | every pass since Dec 3 (latest: Dec 6 12:36 PM Bogota, rc -9 at 1800.1 s) | **0** (`host_main.json` fresh every pass, `pass_secs` < 1440) |
| no_context share of repair_logic pulls | 238 / 412 | demoted (0 new pulls while reg > n) |
| sbfl share of attempts | 274 / 535 | <= 1 per 26 attempts until it keeps |
| exemplar shows | 0 | > 0 (`exemplars.shown`) |
| swarm | B, "confirmed" on 0.0 vs 0.0 | A (`record`), rollback event `no_baseline` |

## Tests

`tests/test_batch12_learning.py` (items 1, 3, 5) and `tests/test_batch12_host.py` (items 2, 4, 6).
