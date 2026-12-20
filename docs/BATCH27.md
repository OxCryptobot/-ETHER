# Batch 27: HTTPError Self-Healing, Poison-Goal Backoff, Memory-Safe Selfcheck & Dead-Route Retirement

## Why (Live 2026-12-19 Audit)
1. **Opaque `infra: HTTPError` 7-hour stall (02:12-09:12 AM COT):** `core/agent/sota.py:_guard` caught `urllib.error.HTTPError` as `OSError` and recorded only `type(exc).__name__`, throwing away the HTTP status code and Ollama's error body. Meanwhile `live_host.ollama_up()` only probed `GET /api/tags` (200 OK even when `/api/chat` returned 500), and `sota` never cooled a goal after infra errors, hammering `fix_test_every_arm_produces_a_distinguishable_prompt` every cycle.
2. **`scripts.host_selfcheck: MemoryError` (04:12 AM COT):** `check_imports()` imported 59 repo modules in-process inside `host_main`, leaving them resident in RAM on the 11.8 GB 1650 host and aborting the pass at `start` under memory pressure.
3. **Unretired zero-keep routes despite `ETHER_ROUTE_LEDGER=1`:** `route_ledger.py` started unseeded from the rotated 2,000-row window (`sbfl` 0/163, `variant` 0/209, `test_import` 0/243 — all below `ETHER_ROUTE_RETIRE_N=300`), ignoring durable `bandit_fix_test.json` lifetime counts (`sbfl` 0/659).
4. **64.57% 7-day duplicate-reply share:** `temp_policy` kept 99.5% of retries at `T=0.0` (1,224 at 0.0 vs 6 at 0.3), so retries after a duplicate reply repeated the same greedy edit.

## What Changed (All Flags Default OFF in Code, Enabled in `config/host_defaults.json`)
1. **Rich `HTTPError` diagnostics + bounded Ollama self-healing (`ETHER_OLLAMA_HEAL=1`, `core/agent/ollama_heal.py`):**
   - `sota._guard` and `_infra` now always log HTTP status code + sanitized/truncated Ollama error body (secret-redacted).
   - On recoverable 5xx/OOM in `scripts/live_edit_tx.py:_ask`, retries once with halved `num_ctx` (floor 2048) + trimmed prompt, and if still failing with a runner-crash/5xx hint, performs a rate-limited, completely windowless (`scripts/win_quiet.py`) Ollama restart (cooldown `ETHER_OLLAMA_RESTART_COOLDOWN_S=300`) and retries once.
2. **Poison-goal infra backoff & rotation (`ETHER_INFRA_BACKOFF=1`, `core/agent/infra_backoff.py`):**
   - Tracks consecutive infra failures per goal in `memory/learning/infra_backoff.json`. After `ETHER_INFRA_BACKOFF_N=2` consecutive infra errors, cools the goal exponentially (`ETHER_INFRA_BACKOFF_S=3600`, cap 6 h), blocks it as `infra_cooling` in `goal_source._blocked`, and rotates once inside `sota.run()` to the next healthy goal. Clears immediately on any non-infra attempt.
3. **Memory-safe `host_selfcheck` (`ETHER_SELFCHECK_LIGHT=1`, `scripts/host_selfcheck.py`):**
   - Runs `check_imports` in a short-lived windowless subprocess (`--inproc`) so 100% of imported module memory is reclaimed by the OS before the learning pass starts.
   - If the host hits `MemoryError`, automatically falls back to `check_imports_ast()` (AST + `compile()` static import/symbol verifier, <15 MB RAM, 0 `sys.modules` bloat).
4. **Bandit-seeded `route_ledger` + duplicate-reply temperature escape (`ETHER_ROUTE_LEDGER_SEED=1`, `ETHER_ROUTE_RETIRE_N=150`, `ETHER_DUP_TEMP_ESCAPE=1`):**
   - `route_ledger.merge_bandit_seed` monotonically seeds strictly zero-keep lifetime counts from `bandit_<kind>.json` (`sbfl` 0/163 -> 0/659). Combined with host default `ETHER_ROUTE_RETIRE_N=150`, immediately retires `sbfl`, `test_import`, and `variant` (615 zero-keep window attempts) while preserving `lint` and `type_check`.
   - `ETHER_DUP_TEMP_ESCAPE=1` bumps ONLY a retry that already hit a duplicate reply at `T=0.0` to `ETHER_DUP_ESCAPE_TEMP=0.25` (capped by `ETHER_TEMP_HOT_MAX`).

## Measured Offline Replay (`docs/results/batch27/replay.json`)
Run `/workspace/ether-venv/bin/python scripts/batch27_replay.py` for exact measured numbers on the live repo.
