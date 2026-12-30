# Batch 31 — Self-Repair, Self-Replenishing Supply, Working Test Growth & a Closed-Loop Strategy Lab

Shipped on `origin/main` (Dec 30, 2026). Single writer (`host_main.py` under `host_supervisor.py`), honest gate
(tool edit + target pass + 0 regressions, reward 0/1), GTX 1650 / `qwen3.5:4b` one call at a time and windowless
Windows spawns (`core/winhide.py`) unchanged. 7 new flags default OFF in code, ON in `config/host_defaults.json`
(97 -> 104 keys), documented in `docs/FLAGS.md`. `ETHER_CAPABILITY_EPOCH` 30 -> 31.

## 0. Priority 1: ETHER had kept edits that broke its own code

Re-auditing every retained `ether keep:` commit since 2026-12-20 with a behaviour-preservation guard found
**14 of 34** retained "lint/type cleanups" that changed behaviour, **10 of the 21** keeps since Batch 30, plus one
collateral keep that adapted a caller to a broken function:

* `core/tool_runtime.py::_default_rose_call` (two type_check keeps): the default model call returned a request dict and
  never called the model; `make_llm_decide_fn` was then "fixed" to JSON-encode that dict.
* `core/verifier.py` (`_empty_variant`, `_returns_value_expected`, `consistency`): the code checker gave a perfect score
  to a function that crashes on empty input and to one that computes nothing (`tests/test_verifier.py` caught both).
* `pep8_reviewer._severity_for_code` (16 of 19 names deleted), `Pep8Report.to_dict`, `shadow_tag.compute` (SIM102 changed the
  condition), `evolution_status` (rewritten), `build_calibrated.mcnemar_p` (parameters changed), two UP031 keeps that
  dropped formatted values, two `batch23_replay` functions.

All 15 functions are restored. **Corrected Batch 30 live result:** the reported epoch-30 rate 20/495 (4.04%) vs
pre-Batch-30 14/547 (2.56%) included 11 harmful keeps; genuine keeps were about 10 of 21 commits, roughly **2.0%**, in
the same range as before. Batch 30 did not demonstrably raise the real keep rate.

Protection (so the repair sticks):
* `core/agent/refactor_guard.py` (wired into `keep_guard.structural`, always on for lint/type goals): path-condition
  equivalence for SIM10x, parameter/call/name-loss checks with a per-rule allowance for calls a correct fix removes,
  UP031 formatted-value checks, `core/verifier.py` protected (also in `goal_quality.PROTECTED_PREFIXES`).
  Calibrated on ruff's own fixes: **0 of 1,491** correct fixes rejected (the morning version rejected 22), while
  **14 of 14** harmful keeps are still rejected.
* `ETHER_REPAIR_LEDGER` (`core/agent/repair_ledger.py`, `config/repair_ledger.json`): lint/type goals on the 15 restored
  functions are blocked (`repair_protected`, also skipped by epoch refresh and the supply); harmful edits are filtered out
  of exemplar memory (experience memory v2 reads the same library); every pass re-audits the last 12 retained keeps
  and records newly found harmful ones in `memory/learning/repair_ledger_live.json` (reported, never auto-reverted).
* The five suite failures beyond the known list are fixed: two verifier regressions (restored code) and three stale
  heartbeat artifacts (pending `medic_hb_*` / superseded `gem_energy_publish_*` archived; sync fix below).

## 1. Self-replenishing goal supply (`core/agent/goal_supply.py`)

When every primary source is dry and selectable < floor, two reserve lint tiers are scanned: tier 1 (PERF/RUF/FURB/SIM
behaviour-neutral rewrites) and tier 2 (UP006/UP045/UP037 annotation modernization). Offline count after repairs:
V3 59 goals (6 repair-protected), tier 1 **85**, tier 2 **1,396** (11 protected). The epoch bump reopens up to 12
exhausted lint/type goals once. Every goal still passes the honest gate and now the refactor guard.

## 2. Heartbeat sync (`scripts/pull_recover.py`)

The self-reconciling pull ran `git checkout HEAD -- <host files>`, which restored pending jobs the host had archived
(live: 3 `medic_hb_*` + 2 old `gem_energy_publish_*` restored on 12-30). Jobs deleted locally stay deleted unless the
incoming tree changed them. The stale jobs in the repo are archived.

## 3. Test growth that actually runs (`core/agent/test_growth.py`)

Live: `test_growth_7d` 0 attempts, lifetime 0 keeps / 24 model tests, all stopped at "stable" (wrong expected values).
Root cause of the stall: `supply()` counted exhausted grow goals as open and asked `candidates()` for the first
`room` targets, which were always the already-known exhausted ones, so 0 of 28 eligible targets were ever added.
* `ETHER_GROW_SUPPLY_V2`: counts only runnable grow goals and skips known ids. Replay on a live-like index: 0 -> 2 new.
* `ETHER_GROW_ORACLE_PROVENANCE`: follows `a, _, b = param.partition('|')` into the module dicts each part indexes
  (resolving `{PHASE_X: ...}` name keys). `hinted_arms` distinct observed outputs **1 -> 6**.
* `ETHER_GROW_ORACLE_SYNTH`: when the model's test fails, ETHER writes a characterization test from verified probe
  observations and runs it through the SAME gate (static, 3x stable, >= 50% mutant kill, 0 regressions). Replay:
  **6 of 10** targets kept, 16 of 30 mutants killed. Tagged `grow_source=oracle_synth` and excluded from model learning
  rates and from the strategy lab; `learning_summary.test_growth.by_source` reports them apart.

## 4. Better attempts, fewer duplicates

* `ETHER_LINT_HINTS` (`core/agent/lint_hints.py`): one-line rule-specific transformation + "change nothing else" for 34
  ruff rules and 7 mypy codes.
* `ETHER_DEDUP_ESCALATE` (`sampling.py`, `sota.py`): live 287/570 (50.4%) graded attempts in 7 days were duplicates. A dedup
  skip on the last planned try ended the attempt (model call spent, nothing gated); the Batch 27 escape only fired at
  T=0.0. Now: one extra try after a dedup skip, temperature above every temperature that duplicated (+0.1, cap 0.45),
  and a byte-identical T=0.0 prompt that already failed starts at 0.25. T=0.0 stays the default (21/328 kept at 0.0 vs
  4/248 hot). Mock replay (`tests/test_batch31.py`): the duplicate that was wasted becomes a keep.

## 5. Closed-loop self-evolution: the strategy lab (`ETHER_STRATEGY_LAB`, `core/agent/strategy_lab.py`)

Wired into the live loop: `sota.run` calls `repair_ledger.reaudit` and `strategy_lab.evaluate` every pass; `sota._one` runs each
attempt under `strategy_lab.applied()`; trajectories carry `lab`; `learning_summary` publishes `strategy_lab` and
`attribution.by_lab`.
* One A/B at a time on one allowlisted prompt/sampling knob (never a gate or guard): lint_hints, dedup_escalate,
  type_ast_context, localize_error_span, dup_avoid_diff, escalate_cap. This fixes the Batch 30 confound (13 flags,
  identical 20/495).
* Reward = honest-gate keep minus keeps the repair ledger later marks harmful.
* Promote at P(B>A) >= 0.95 with >= 40 attempts/arm; keep A at <= 0.05 or after 240 attempts; watch the promoted value
  for 40 attempts and roll back if credibly worse; next experiment starts automatically; re-run after 14 days.
* Simulation (60 runs each, a look every 20 attempts): equal arms 1.7% false promotion; 4% -> 10% promoted 65%;
  10% -> 4% wrongly promoted 3.3% (the watch window can still roll it back).

## Verification

See `docs/results/batch31/replay.json` (offline) and the commit message for the test run. Live effect is measured by the
1650 after it applies Batch 31: `learning_summary.strategy_lab`, `repair_ledger`, `test_growth.by_source`, `attribution.by_epoch["31"]`.

## Remaining gaps

* Real (non-harmful) keep rate is about 2%; type_check uses about 59% of attempts at about 1.7% yield.
* Model-written tests have never passed the gate; only tool-synthesized ones do (reported separately).
* The lab needs about 80 eligible attempts per experiment (about a day at the current rate).
* Ledger blocks are permanent until regenerated; harmful keeps found live are reported, not reverted.
