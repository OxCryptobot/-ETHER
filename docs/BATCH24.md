# Batch 24 — Durable Route Ledger, T=0.0 Duplicate-Reply Breaker, Test-Growth Context & Retry, Static-Bug Lint Supply

## Live diagnostics baseline (origin `eb697e5b60`, Dec 18, 2026 9:39 PM COT)
- **Host:** supervisor up since Dec 18 1:39 PM COT (cycle 127, health ok, Ollama up), cycling every ~30 min. Latest live keep: Dec 18 7:27 PM COT (`28ea56f832`, `type_arg_type_es_replay_bench_greedy`).
- **Dec 15–18 pause cause (`supervisor.json` `gaps`):** PC rebooted (`down_from: 2026-12-15 20:05:16 COT`, `up_at: 2026-12-18 13:39:04 COT`, `gap_s: 236028.1`, `boot_s: 186.1`, `rebooted: True`). Earlier gap Dec 14 9:02 AM → Dec 15 4:33 PM COT (`rebooted: False`, 31.5 h).
- **Learning (`learning_summary.json`, 2,000-row rolling window):** 42 kept / 1,827 real graded attempts (2.30 %), **0.668 keeps/GPU-hour** across 62.9 GPU-h (up 3.5× from 0.188 pre-Batch 23), revert rate 38.2 %, 110 regressions caught, `filler_7d = 0.0` across 1,436 attempts.
- **By route:** `type_check` 36/617 (5.8 %), `lint` 3/103 (2.9 %), `planted` 1/3, `test_growth` 1/31 (3.2 %), `test_import` 1/413 (0.24 %), `sbfl` 0/272 (un-retired!), `variant` 0/301 (retired), `frame` 0/52, `test_import_assign` 0/35.
- **Memory A/B:** `mem` 21/715 (2.94 %) vs `ctl` 18/816 (2.21 %), `P(mem better) = 0.8155`.
- **Temperature (7d):** `0.0` 35/1,411 vs `0.7` 0/1 (Batch 23 temp fix eliminated the 0.7 burn).
- **Queue:** 204 open, 49 selectable (130 runnable under budget), 45 done, `next_retry` Dec 22 2026.
- **Gate & baseline cache:** median attempt 53.3 s (model 36.0 s, gate 11.5 s); `lazy_skip: 1,600`, `file_partial: 70`, `file_stored: 17`, `file_miss: 6`.

## Root causes addressed
1. **`sbfl` resurrection bug:** `trajectories.jsonl` rotates at `MAX_TRAJ=2000`. `goal_source.retire_report()` counted only the 2,000-row window, so when 223 older `sbfl` rows aged out, its count fell from 495 to 272 (< 300) and it un-retired itself (`since_last: 3`). `variant` (0/301) would resurrect as soon as 2 rows age out.
2. **50.9 % `dup_share` & `no_edit: no_change` at `T=0.0`:** With 99.9 % of attempts now at `T=0.0`, retrying a goal often re-selected the same bandit arm with empty `feedback=""`, reproducing the exact same failed/unchanged reply and burning full ~36 s GPU calls.
3. **`test_growth` 1/31 (27/31 failing at `stable`):** `test_growth.prompt()` showed only the target function body — hiding module-level constants (`TEMPLATES`, `CONTEXT_HINTS`) and helpers (`coerce_int`) needed to assert exact outputs — included side-effecting candidates (e.g. `chat_post`), and had zero retry when a generated test had a minor assertion/call mismatch on unchanged code.
4. **Static-bug `lint_ext` supply at 0:** Current `LINT_EXT_RULES` had 0 open findings on the repo, leaving almost all non-test supply on `type_check`.

## Changes (all behind off-switches in `docs/FLAGS.md`, enabled in `config/host_defaults.json`; honest gate unchanged)
- **`ETHER_ROUTE_LEDGER`** (`core/agent/route_ledger.py`, `outcome.py`, `goal_source.py`, `learn_stats.py`): persists cumulative per-route `n`, `kept`, `last_at`, and `retired_ever` in `memory/learning/route_ledger.json`. Monotonically reconciles with the current trajectory window on load. Once retired (`n >= 300`, `kept == 0`), a route stays retired across rotations; only a genuine probe keep lifts retirement.
- **`ETHER_DEDUP_RETRY`** + **`ETHER_DEDUP_STUCK_N=2`** (`sampling.py`, `bandit.py`, `sota.py`, `goal_source.py`):
  - `bandit.choose()` rotates to untried arms for the goal on retries (`tries > 0`).
  - `sota.py` seeds concise 1-line prior-attempt failure feedback on `tries_before > 0`.
  - Goals with >= 2 consecutive `duplicate reply` or `no edit: no change` outcomes are cooled early to `MAX_TRIES` via `goal_source.mark_exhausted()`.
- **`ETHER_GROW_CONTEXT`** + **`ETHER_GROW_RETRY`** (`core/agent/test_growth.py`):
  - `referenced_context()` appends referenced module-level constants and helper functions (capped to `ETHER_GROW_CONTEXT_CHARS=1200`) to the `test_growth` prompt, and filters out functions calling obvious side-effect helpers (`chat_post`, `subprocess`, `requests`, etc.).
  - When a generated test fails at `static` or `stable`, `attempt()` runs one repair call feeding back the exact failure reason and pytest traceback, then re-runs the exact same honest gate (3x stability + >= 50 % mutant kill + 0 regressions).
- **`ETHER_SUPPLY_LINT_V2`** (`core/agent/goal_supply.py`): appends `B007, B018, B023, B904, B905, F541` to `lint_ext`.

## Measured (offline replay, `scripts/batch24_replay.py` -> `docs/results/batch24/replay.json`)
| item | before | after |
|---|---|---|
| route retirement across `MAX_TRAJ=2000` rotation (`sbfl` 495->272, `variant` 301->290) | both resurrect (0 retired) | **both stay retired** (2 resurrections prevented; probes still fire every 200 other attempts) |
| T=0.0 retry on stuck goal (live `dup_share = 50.9 %`) | same arm + empty feedback, 3 tries burned | rotates to 4 untried arms, 152-char prior feedback seeded, early-cooled after 2 dups (1 GPU call saved per stuck goal) |
| `test_growth` candidate context (live 31 candidates) | 0 % module context, 2 side-effect funcs included | **16 of 29 (55.2 %) enriched** (median 750 chars of constants/helpers), 2 side-effect funcs filtered |
| `lint_ext` function-scoped goals on repo | 0 goals | **15 new goals** (B905: 7, B007: 3, F541: 3, B904: 1, B023: 1) |

## Verification
- `tests/test_batch24.py`: 16 tests covering route ledger persistence/rotation/probe-keep, arm rotation, prior feedback, early stuck cooldown, test_growth context/filtering/retry, lint_ext v2, and flags/defaults/docs.
- Full suite in `/workspace/ether-venv` + `scripts/known_failures.py`: 0 new failures beyond the 68 tracked known failures.
- Ruff E/F (ignoring E501, E402) on changed files: 0 new findings.

## Next (Batch 25)
1. Live verification of `dup_share` drop (target < 20 % from 50.9 %), `test_growth` conversion lift (from 1/31), and `route_ledger` holding `sbfl`/`variant` retired.
2. Check `memory_ab` (currently `P = 0.8155` on 715 vs 816) — once it crosses 0.95, Batch 22 adaptive split shifts to 80/20 automatically.
3. Spec-drift triage of the 61 test-body assertion failures so `test_import` (currently 1/413) gets clean bug targets.
4. CPU/GPU overlap (prepare next prompt, retrieval, and target-stage setup while the model runs).
5. Tracked `artifacts/jobs/pending` cleanup so supervisor reconcile stops restoring pruned historical `medic_hb` / `gem_energy_publish` files.
