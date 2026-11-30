# Batch 11: the host drives itself (2026-11-27)

Branch `ether-batch11-auto` on origin `main` `b50173cadf` (batch 10 live: `0b56680fa3`).

## Why the host needed a human (live evidence, origin artifacts read 2026-11-27)

| # | Blocker | Evidence | Code |
|---|---------|----------|------|
| 1 | Queue empty with 95 open goals, no self-refill | `host_main.json` 03:06Z: `next_goal` none, `real_queue.open` 95, `sota_stale` 194,005 s; last attempt 2026-11-24 | `core/agent/goal_source.py` `ranked()` live-only filter (~983), `_blocked()` exhausted, `readmit()` 48 h x 2^r cooldown, max 2 rounds; `core/agent/planted.py:40` and `core/agent/scouts.py:28` default off; nothing turned them on |
| 2 | `ETHER_GOAL_LIVE_ONLY=1` set user-wide | leaked into tests (batch 10 fix 1) and filters fix_test goals to the ~145 live files | `core/agent/planted.py:81` |
| 3 | Pull divergence never healed | `pull_diverged.json`: streak 257, ahead 1 ("1650 app attach", artifacts only), behind 98 | `scripts/host_supervisor.py` `git_pull` ff-only, `_pull_health` "No reset"; `scripts/host_main.py` `_pull` -> `origin_publish.sync_writer` rebase, aborts on artifact conflicts |
| 4 | Every behaviour switch was a hand-set env var | Phase A list in chat; no committed config read by the host | `scripts/host_main.py`, `scripts/host_supervisor.py` |
| 5 | Phase B (swarm) needed a person to flip and to judge | `ETHER_SWARM` env only | `core/agent/swarm.py:35` |
| 6 | Publish: 20 s timeout raised (TimeoutExpired skipped every fallback); a failed push left a local commit (-> #3) and retried each pass | `scripts/origin_publish.py` `make_runner` | |

## Fixes

1. `core/agent/refill.py` (new): at the start of every writer pass, when real selectable == 0, climb
   widen live-only (sticky 24 h) -> force readmit (cooldown skipped, +2 rounds) -> unpark aborts older than 24 h ->
   scouts (CPU scan shard + lint) -> planted goals. Stops at the first rung that yields a goal. Every rung is
   logged in `artifacts/self_drive.json` (published). No rung makes a PASS; planted stays `planted: true`.
2. `scripts/pull_recover.py` (new), called by `host_supervisor.git_pull` when ff fails: artifact-only local commits ->
   park artifacts, `reset --keep origin/main`, restore them as edits; dirty artifacts -> ff; local code commits ->
   merge, artifact conflicts take origin, a code conflict aborts and the host keeps running its code (health flags
   it). `host_main._pull` no longer rebases when the supervisor owns the loop. `ETHER_PULL_RECOVER=0` = batch 10.
3. `config/host_defaults.json` + `scripts/host_config.py` (new): committed defaults applied by the supervisor
   (child env) and the pass; the owner's env wins; `ETHER_EXPLICIT_KEYS` records which keys the owner set.
4. `scripts/autopilot.py` (new): `ETHER_SWARM=record` by default; after 6 healthy hours -> `1`; after 6 GPU-hours
   in phase B, real kept/GPU-hour vs phase A; drop > 10 % -> back to record, no re-promotion for 7 days.
   `artifacts/autopilot.json` (published).
5. `scripts/origin_publish.py`: network git calls 120 s; timeout = failed step (rc 124), not an exception; failed
   push -> backoff 120 s x 2^(n-1) (max 1 h, kept edits ignore it), `fail_streak` in `git_push.json`.

W47 (goal_index cross-process lock): not needed for correctness today: every goal_index writer runs inside the
writer pass, which holds `artifacts/tick.lock` (`scripts/host_main.tick`). Left open for a multi-process future.

## Tests

`tests/test_batch11_auto.py`: 27 tests (real git repos for every pull-recovery case, refill ladder, defaults,
autopilot promote / rollback / confirm / owner override, publish backoff and timeout).
