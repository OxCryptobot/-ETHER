# Batch 32 — Yield-Weighted Route Budgeting, Grounded Model-Test Exemplars, Live Auto-Block & Sequential Strategy Lab, and Mypy Micro-Hints (Epoch 32)

## Live 1650 Baseline (Dec 30, 2026 — COT, Epoch 31 Confirmed Live)
Batch 31 (`c7c7871864`) was pulled and applied unattended by the 1650 host (`config.defaults: 104`, `health: ok`, `health_signals: []`, `cycle: 37`, `0` failures, `0` pull failures, `selfcheck.ok: true`).
- **Live Epoch 31 keeps:** **9** new `ether keep:` commits landed between 4:57 PM and 6:20 PM COT (all `grow_*` tests), with **0/9** rejected by `scripts/keep_audit_refactor.py`.
- **Live `learning_summary.json` (5:54 PM COT):** `attribution.by_epoch["31"]` recorded **7 keeps / 14 attempts (50.0% keep rate, 11/14 gate_reached)** vs epoch 30's 4.04% (20/495) and pre-Batch 30's 2.82% (14/497). Two more keeps landed at 6:18 PM and 6:20 PM COT.
- **`test_growth.by_source`:** Model-written tests broke out to **5/26 kept (19.2%)**, alongside **2/2 `oracle_synth`**.
- **Queue & guards:** `real_queue.selectable` rebounded from **0 → 15** (115 open, 58 done, 89 exhausted, 10 route_retired, 1 repair_protected). `repair_ledger` reported `live_checked: 14, live_found: 0`, while `keep_audit` actively blocked destructive `PIE810` and `C420` rewrites live. `strategy_lab` is active on `lint_hints` (phase `ab`).
- **Remaining bottlenecks addressed by Batch 32:** `type_check` still consumed **58.7%** (596/1,015) of graded attempts at only **~2.0%** raw (~1.7% verified) yield; `mypy:list-item` (0/24), `mypy:dict-item` (0/12), `mypy:no-redef` (0/25), `mypy:union-attr` (1/110), and `mypy:attr-defined` (1/99) dragged down type-check yield; `strategy_lab` required 40 attempts/arm before any verdict; and `repair_ledger.reaudit()` only filtered harmful exemplars on read rather than purging them on disk.

## Batch 32 Pillars (All New Flags Default OFF in Code, Enabled in `config/host_defaults.json`, Epoch 31 → 32)

1. **Yield-Weighted Dynamic Route Budget (`ETHER_ROUTE_YIELD_BUDGET=1`):**
   - `core/agent/route_share.py` + `core/agent/goal_source.py`: Subtracts `repair_ledger.harmful_ids(root)` from route keeps, tightens shrinkage prior (`min(prior_n, 20)`), and caps proven low-yield routes (`n >= 40`, verified `p < 0.03`) at `ETHER_ROUTE_LOW_YIELD_CAP` (0.35) whenever higher-yield runnable routes exist, redistributing budget while preserving `min_share` (5%).
   - **Offline replay (`docs/results/batch32/replay.json`):** Shifts `type_check` target share **19.66% → 14.18%** and lifts `test_growth` **40.72% → 50.94%**, increasing expected verified keeps/GPU-hour by **+8.40%** (`5.0905 → 5.5182`).

2. **Model-Written Test Breakthrough (`ETHER_GROW_MODEL_EXEMPLARS=1`):**
   - `core/agent/test_growth.py`: Injects one compact grounded verified test from `tests/grown/` as a 1-shot structural template into `prompt()`, and on `stable` failures extracts exact pytest failure/assertion lines (`extract_pytest_failure`) for a surgical assertion-repair retry before falling back to `oracle_synth`. Strictly keeps `grow_source` (`model` vs `oracle_synth`) separated.
   - **Offline replay:** **10/10** exemplar hits across live `tests/grown/` (avg 496.6 chars), surgical failure extraction verified.

3. **Closed-Loop Auto-Block & Sequential Strategy Lab (`ETHER_REPAIR_AUTO_BLOCK=1`, `ETHER_LAB_SEQUENTIAL=1`):**
   - `core/agent/repair_ledger.py` + `core/agent/exemplars.py`: When `reaudit()` detects a new harmful retained keep live, it appends to `memory/learning/repair_ledger_live.json` (never dirtying tracked `config/repair_ledger.json`) and physically purges matching rows from `memory/learning/exemplars.json` on disk while propagating to `strategy_lab` and `route_share`.
   - `core/agent/strategy_lab.py`: Adds bounded sequential early-stopping (`B_early` at `P >= 0.985`, `A_futile` at `P <= 0.025` once both arms reach `ETHER_LAB_SEQ_MIN_N=20`) and expands the safe experiment queue with `grow_model_exemplars` and `type_micro_hints`.
   - **Offline paired Monte Carlo replay:** Zero false-promotion inflation on null (7.5% vs 8.0% fixed), 63.5% detection on `4% → 10%` lift, and 100% detection with **-13.1% fewer attempts** (`94.0 → 81.7`) on `4% → 20%` strong lift.

4. **Live `type_check` Precision Upgrade (`ETHER_TYPE_MICRO_HINTS=1`):**
   - `core/agent/lint_hints.py` + `core/agent/goal_source.py` + `core/agent/sota.py`: Adds missing high-frequency mypy hints (`list-item`, `dict-item`, `no-redef`, `index`, `var-annotated`, `misc`), emits AST/error-extracted surgical micro-hints (`type_micro_hint`), and runs a pre-gate type-patch sanity check (`check_type_patch_sanity`) rejecting newly introduced `# type: ignore` silencers or stubbed function bodies.
   - **Offline replay:** **5/5** mypy micro-hints generated, **2/2** pre-gate sanity catches, clean patches allowed.

5. **Capability Epoch 31 → 32 & Pending Job Cleanup:**
   - Bumped `ETHER_CAPABILITY_EPOCH` to `32` and registered all 5 Batch 32 flags in `core/agent/attribution.py` and `config/host_defaults.json` (104 → 109 flags).
   - Archived stale `artifacts/jobs/pending/medic_hb_20261230_221133.json` to `artifacts/jobs/done/`.
