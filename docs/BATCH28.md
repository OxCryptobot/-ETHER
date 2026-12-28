# Batch 28 — Structural Gate V2, Autonomous Supply & Epoch Refresh, Test Growth Fix, Failed-Diff Avoidance

Evidence baseline (Dec 24–28, 2026 live 1650 host artifacts):
- Rolling learning: 28 keeps / 1,263 attempts (2.22%), all from `lint` (15/144) and `type_check` (13/690).
- Queue starvation: `real_queue` hit **63 open, 0 selectable** (53 final exhausted, 10 `route_retired`), causing `host_main` health `degraded` and `next_goal: none`.
- `gems/rose_quartz/burst.py` had two corrupt keeps (`f6a3e64f6a` replaced `_budget_ok()` with a 1-line stub `def _budget_ok(self, budget: int, cost: int) -> bool: return cost <= budget`; `03704c46bd` changed `chat()` to call `_budget_ok("self", "budget", "cost")`).
- `test_growth`: 0 keeps / 47 attempts (`mutants: 0`, 36 failed at `stable`, 11 `?`).
- `dup_share`: 65.2% (7d 64.2%), even as `ETHER_DUP_TEMP_ESCAPE=1` lifted T=0.25 from 0/59 to 6/214.
- `memory_ab`: `mem` 13/541 (2.40%, target_pass 6.28%) vs `ctl` 15/675 (2.22%, target_pass 5.04%), `p_mem_better` = 0.59.

## Pillars Shipped (all flags default OFF in code, ON in `config/host_defaults.json`)

### Pillar 1 — Restore `gems/rose_quartz/burst.py` & Structural Gate V2 (`ETHER_STRUCT_GATE_V2=1`)
- Restored the daily-call counter in `gems/rose_quartz/burst.py::_budget_ok()` (typed `st: Dict[str, Any]` so mypy is clean) and `if not _budget_ok():` in `chat()`.
- Added three AST structural guards in `core/agent/keep_guard.py` under `ETHER_STRUCT_GATE_V2=1`:
  1. **Signature drift (`_sig_drift`)**: rejects adding `self`/`cls` to a module-level function or changing required parameter counts.
  2. **Dummy parameter-name string literals (`_dummy_str_args`)**: rejects new calls passing string literals matching the callee's parameter names (e.g. `_budget_ok("self", "budget", "cost")`).
  3. **Stateful/logic body stubbing (`_stateful_stub`)**: rejects collapsing a `>=3`-statement stateful/call-bearing function (even `<25` lines) into a trivial 1-statement comparison/return stub.
- **Replay result**: `f6a3e64f6a` and `03704c46bd` both passed V1 (`ok: True`) and are both **rejected** by V2 (`ok: False`).

### Pillar 2 — End Queue Starvation (`ETHER_SUPPLY_AUTOGROW=1`, `ETHER_QUEUE_EPOCH_REFRESH=1`, `ETHER_CAPABILITY_EPOCH=28`)
- Added `LINT_EXT_RULES_V3` in `core/agent/goal_supply.py` (crisp, single-function, zero-new-import Ruff rules: `C401, C408, C416, C420, SIM102, SIM103, SIM108, SIM114, RET503, RET504, PIE808, PIE810, UP031, UP034, B010`).
- Added starvation cooldown bypass in `core/agent/scouts.py`: when `selectable == 0` and `ETHER_SUPPLY_AUTOGROW=1`, bypasses dry exponential backoff with a safe `ETHER_SCOUT_STARVE_COOLDOWN_S` (300 s) floor.
- Added `epoch_refresh()` in `core/agent/goal_source.py` (wired into `core/agent/refill.py::keep_floor`) so exhausted `lint`/`type_check` goals from an older capability epoch can be selectively reopened once per epoch (up to `ETHER_EPOCH_REFRESH_MAX=12`, skipping retired routes).
- **Replay result**: `lint_ext` discoverable goals jump from **3 -> 74 (+71 net new selectable goals)** on the live repo.

### Pillar 3 — Fix `test_growth` Zero-Mutant / Zero-Yield Bug (`ETHER_GROW_MUTANT_FIX=1`)
- Root cause: `referenced_context()` let the first large module constant (e.g. `STRATEGY_BEHAVIOUR`, `TEMPLATES`) consume the entire 1,200-char cap and truncate later referenced symbols (`CONTEXT_HINTS`, `SCOPE_HINTS`, `_ALIASES`), causing 36/36 generated tests to guess wrong return values and fail at `stable` before reaching `mutation`, leaving `mutants: 0`.
- Fixed under `ETHER_GROW_MUTANT_FIX=1` in `core/agent/test_growth.py`:
  - Fair per-symbol context slicing in `referenced_context()` so all referenced module definitions appear.
  - Pre-verifies `>=2` compiled mutants in `candidates()` and prioritizes self-contained / untruncated-context functions.
  - Safer decorator span calculation in `mutants()` and early `target_mutants` telemetry in `check()`.
- **Replay result**: **28** viable candidates with `>=2` compiled mutants; `hinted_arms` context now includes all 3 constants (`STRATEGY_BEHAVIOUR`, `CONTEXT_HINTS`, `SCOPE_HINTS`); real test on `core/learning.py::phase_for` passes 3x stability + kills **3/6 mutants** (50%, 0 regressions, `stage: kept`).

### Pillar 4 — Prompt-Level Failed-Diff Avoidance (`ETHER_DUP_AVOID_DIFF=1`)
- Added `compact_diff()` and `failed_diff_block()` in `core/agent/sampling.py`, wired into `core/agent/sota.py` (in-session + persisted retry injection) and local `trajectories.jsonl` persistence in `core/agent/outcome.py` (not published to `learning_summary.json`).
- Strictly token-budgeted (`<= ETHER_DUP_AVOID_CHARS = 350`) `PREVIOUS FAILED ATTEMPTS (DO NOT REPEAT):` block showing exact compact `-/+` hunks + short failure reasons.
- **Replay result**: 214 chars <= 350 budget, clearly distinguishing failed diff hunks and exact failure reasons.

### Pillar 5 — Memory A/B Slip Diagnosis & Boilerplate Deduplication
- **Diagnosis**: `mem` still outperforms `ctl` on keep rate (**2.40% vs 2.22%**), `gate_reached` (**41.6% vs 38.2%**), and `target_pass` (**6.28% vs 5.04%**). The drop in `memory_ab_p_mem_better` from 0.87 -> 0.77 -> 0.59 reflects:
  1. Small-n variance during Dec 22–24 queue exhaustion (~14 keeps per arm; a 1-keep swing shifts Beta posterior by ~0.15).
  2. Generic `avoid_shown` boilerplate firing on **519/541 (95.9%)** of `mem` prompts, consuming 4B context budget without concrete diff detail.
- **Fix**: In `core/agent/experience.py::avoid()`, when `ETHER_DUP_AVOID_DIFF=1` and a trajectory row carries a concrete `failed_diff`, skip generic `"duplicate reply"` / `"tests failed"` boilerplate so the concrete diff block replaces it cleanly.

### Pending-Job Hygiene
- Archived 5 stale `artifacts/jobs/pending/medic_hb_*.json` jobs to `artifacts/jobs/done/`.

See `docs/results/batch28/replay.json` for full machine-generated metrics.
