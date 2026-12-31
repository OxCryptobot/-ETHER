# ETHER roadmap: a self-learning, self-growing coding agent on a GTX 1650

The goal is an agent that finds real defects, fixes them, proves each fix, and gets better at it on its own. Hardware
is fixed: GTX 1650 4 GB VRAM, 11.8 GB RAM, qwen3.5:4b through Ollama, one model call at a time. The honest gate
(target test passes, 0 regressions, tool edit, reward 0/1) defines progress and is never weakened.

## Where we are (measured, origin artifacts 2026-12-09)

| metric | value |
|---|---|
| real graded attempts / keeps (lifetime) | 995 / 11 (1.1%) |
| keeps by route | test_import 7/264, lint 2/62, sbfl 0/472, test_import_assign 0/14 |
| last 24 h | ~40 attempts, 0 keeps |
| queue | 71 open, 50 selectable after batch 18 (was 4) |
| time in a host pass | attempts 79%, scan shard 14%, other 2%; the batch 18 prune took 518 s of a 904 s pass (fixed in batch 19) |
| inside an attempt (batch 17 telemetry) | model call 28-77 s, target stage 15-41 s, eager baseline 225-319 s when it ran |
| replies that never parsed | 84 "no function" + 73 syntax errors out of ~1,170 rows (13%) |

The model rarely produces a correct fix (about 1 in 90 graded attempts). Most of the leverage is in (1) more and
better goals, (2) putting the right context and examples in front of the 4B, (3) not spending GPU or wall time on
attempts that cannot be kept.

## Honest metrics (the only definition of progress)

1. **keeps/GPU-hour**: keeps divided by the summed seconds of real attempts. Baseline: ~0.11 recorded, 0.25 expected
   with route shares (estimate).
2. **total keeps**: kept edits that pass the gate. Every keep is a real repo improvement.
3. **queue supply**: open and selectable goals plus new real goals per day. Supply bounds total keeps: at 3 tries per
   goal, 53 goals hold about 1.5 expected keeps.

Secondary, for diagnosis only: graded share (an attempt reached the gate), unparsed share, seconds per attempt by
phase, regression-revert rate. None of these count as progress.

## Pillars

### 1. Goal supply (self-growing)
- **Failing-test mining** (running): the scan walks 8 test files per pass, 322 files in total.
- **Variants of failed goals** (batch 19): an exhausted goal gets one new goal per alternative place its failing
  test points at, either on the traceback or among the functions it imports. Same node id, same gate.
- **Lint and type findings**: ruff real-bug rules (batch 19 lint_ext). Next is mypy at a daily cadence. Its
  name-defined, attr-defined and call-arg errors inside functions are concrete, machine-checked defects. mypy is
  CPU-only and fits the 1650 box.
- **Test-growth goals** (a new goal kind with its own honest gate): add a test for an uncovered function. To be
  kept, the test must pass on the current code 3 times (not flaky), kill at least 1 mutant of the function
  (mutation check), and change nothing outside tests/new files. This is the only honest way to create goals from
  coverage gaps, because the oracle is the current behaviour plus a mutant it must reject. Model-written "expected
  values" never become fix goals.
- **Mutation testing** feeds the test-growth goals: mutants that survive mark weak tests. Mutants themselves are
  never goals and never counted as keeps.
- **Its own past failures**: "no function", syntax, structure-blocked and regression rows give the context for a
  retry (feedback), the variant targets and the hard-negative examples (pillar 2).

### 2. Learning from experience (self-learning without fine-tuning)
QLoRA on a 4B needs more than 4 GB VRAM, so weights stay frozen on the 1650. Learning lives in the context and the
policy:
- **Edit memory**: kept diffs with their failure text, route and error kind, plus failed edits with the gate's
  verdict. Retrieve top-k by error-kind/route/token overlap as few-shot examples (positives), and "this was tried and
  failed because ..." lines (negatives). **Batch 20: done as memory v2** (kept edits + avoid rules, 900-char block,
  deterministic per-attempt A/B, learning_summary.memory_ab). Offline, retrieved keeps did not resemble later keeps
  more than random ones (Jaccard 0.044 vs 0.052 on 11 keeps); the A/B decides.
- **Bandits per route x error kind**: Thompson sampling over prompt arms, reply caps and temperatures. Route shares
  (batch 18) are the outer bandit.
- **Prompt and format policy**: constrain replies to the one shape the gate needs (the span window or exactly one
  function) with Ollama's format/grammar where possible. This targets the 13% of replies that never parse.
  **Batch 20: done** (contract prompt + stop sequences on the host, JSON schema mode behind a flag, lint reply caps
  that fit the function: 40 of 91 "no function" rows were lint goals cut at 240 tokens).

### 3. Throughput
- **Lazy baseline everywhere** (batch 17 + 19): the baseline runs only after the target stage passes.
- **Test-impact selection**: the full gate runs the guard suite of affected tests. Next is caching node-level results
  per code tree and selecting by import graph plus coverage spectra, so the core/full stages shrink.
- **Idle time**: passes run back to back; the post-pass nap is now 10 s. The scan shard (14% of pass time) runs only
  while the queue needs it (next).
- **One call at a time stays**: the 1650 cannot batch. The CPU does the gate work while the GPU is idle between
  calls (future: overlap the next prompt build and retrieval with the current gate run).

### 4. Reliability and scalability
- Single writer under host_supervisor, a canary on every pull with rollback, hidden spawns (core/winhide), a pass
  time budget, abort backoff and parking. Keep it this way.
- Scale by worktrees and more goal sources, not by parallel model calls on the 1650. A second GPU host would be a
  second writer on its own branch, merged by a gate-checked fast-forward.
- Known failures are tracked (tests/known_failures.txt), never skipped: they are the work queue.

## Ranked next batches (expected gains are estimates)

| # | batch | what | expected measurable gain |
|---|---|---|---|
| 20 ✓ | **Experience memory v2** (batch 20) | retrieve kept and failed edits by error kind/route; negatives in the prompt; A/B against no memory on matched goals | keep rate 1.1% → 1.5-2% on matched goals (needs about 200 attempts to confirm) |
| 21 ✓ | **Reply format lock** (batch 20) | grammar/format-constrained replies (one function or the window only), with a deterministic check before the gate | unparsed 13% → under 5% of attempts; about 8% more graded attempts per GPU-hour |
| 22 ✓ | **Test-growth goals** (batch 21) | new honest goal kind: pass 3 times, kill a mutant, new test files only | +20-60 real goals per day on the 1650, each a permanent suite improvement |
| 23 ✓ | **Type-finding supply** (batch 21) | daily mypy pass to lint-style goals (name/attr/call errors inside functions) | +5-30 goals once (repo-dependent), then a trickle |
| 24 ½ | **Node-result cache + impact selection** (batch 21: impact + core reuse; batch 22: file-level baseline cache across attempts; script-run / glob tests still uncached) | reuse per-node results across attempts on the same code tree; select the core stage by import graph plus spectra | gate seconds per graded attempt -30-50% |
| 25 | **Overlap CPU work with the GPU** | build the next prompt, retrieval and the target-stage setup while the model runs | +10-15% attempts per hour |

## Progress

Batch 23 (docs/BATCH23.md) closes the queue-starvation, scan-waste and 600 s baseline-cap gaps found live on 2026-12-12.

| batch | delivered | measured |
|---|---|---|
| 17 | staged gate telemetry, lazy baseline (fix_test), code-only baseline cache key | eager baseline 225-319 s skipped when the target stage fails |
| 18 | route shares, reply repair + retry, resolved-goal prune | selectable 4 → 50 (replay) |
| 19 | lazy baseline everywhere, change-gated prune, goal supply, 10 s nap | prune 518 s → capped at 16 nodes per run |
| 20 | memory v2 + A/B, reply format lock, lint reply fit, route floor, runnable_under_budget | lint caps 240 → 449-622 tokens; stop sequences cut 0 of 2,938 repo functions; route floor replay selectable 1 → 5; memory block about 162 tokens on average (estimate) |
| 21 | test-growth goals (own gate: 3 stable runs, >= 50% mutants killed, 0 regressions), mypy goals, impact selection + core-stage reuse, supply / prune visibility | 32 grow candidates / 165 mutants, ~9.5 s per check on CPU; 23 type goals; guard misses ~75 reachable test files per edit (finding), 2.3 files per run re-aimed, reuse ~25 s per full stage (estimate); impact graph 0 misses on 30 broken modules |
| 22 | hang-proof supervisor (tree kill, watchdog, stale-lock takeover, gap log), route retirement (sbfl), type_check route split, file-level baseline cache, adaptive memory A/B split, learn_stats | replay: expected keeps per GPU hour 1.295 -> 1.565 (+21 %), type_check share 0 -> 19.8 %, sbfl 7.2 % -> 0; file cache: 10 of 14 guard files reused after an unrelated keep (87 -> 76 s; uncertain files dominate) |
| 23 | queue floor (eager readmit, retired-before-exhausted, starvation supply), extended mypy codes, tracer-free scans + scout backoff, decaying hot re-probe + T cap 0.3, sharded checkpointed baseline, pending-job pruning | replay: mypy pool 21 -> 72 goals; queue reconstruction selectable 0 -> 6; scouts 7.67 -> 0.60 h per day; hot attempts 9.8 -> 0.6 per 1,000 graded; a 624 s suite over the 600 s cap: 3 aborts -> 1 complete sharded baseline (636 s) |
| 24 | durable lifetime route ledger (survives MAX_TRAJ=2000 rotation), T=0.0 duplicate-reply breaker (arm rotation + prior failure feedback + early stuck cooldown), test_growth referenced context + 1-shot repair retry, static-bug lint_ext v2 rules | replay: 2/2 dead-route resurrections prevented (sbfl 495->272, variant 301->290); test_growth 16/29 (55.2%) candidates enriched (median 750 chars), 2 side-effect funcs filtered; lint_ext 0 -> 15 static-bug goals |
| 25 | cross-file agentic symbol context, fast pre-gate static self-repair, spec-drift triage for 0-source-frame test-body assertions, read-only CPU/GPU overlap prefetch, pending-job hygiene | replay: 61/68 (89.7%) known failures filtered as spec_drift (all 7 real crashes preserved); pre-gate ruff check 0.01 s (~11.49 s saved per caught fail); 11/45 (24.4%) live type_check goals enriched with cross-file signatures; tracked pending jobs 108 -> 2 |

Batch 24 (docs/BATCH24.md) fixes route resurrection across trajectory rotation, breaks 50.9% T=0.0 duplicate-reply loops, enriches/retries test_growth, and adds 15 static-bug lint_ext goals.
Batch 25 (docs/BATCH25.md) adds cross-file agentic context, fast pre-gate static self-repair, spec-drift triage, read-only CPU/GPU overlap prefetch, and tracked pending-job cleanup.
Next (batch 26): measure live Batch 24+25 gains, multi-hunk caller+callee signature fixes, cacheable script-run/glob tests.
The memory A/B needs about 200 graded attempts per arm before its keep rate means anything.

## Optional hardware note
A RAM upgrade to 32-64 GB would let a larger mixture-of-experts model (active parameters about 3-4B) run with CPU
offload at usable speed. That is a likely step up in fix quality at similar GPU memory. This is a note only; the plan
above assumes the current 11.8 GB.

## Batch 26 (shipped)
- Safe dynamic baseline caching (`ETHER_BASELINE_DYNAMIC_CACHE`, `core/agent/gate_stages.py`): 8/15 uncertain test files safely cached (95.5% -> 97.9% coverage), 0 false hits.
- Coordinated 2-file `type_check` edits (`ETHER_CROSS_FILE_TYPE_FIX`, `core/agent/cross_file_type.py`): optional atomic 2-file caller+callee edits under the full unchanged honest gate.
- Error-code-matched memory sharpening (`ETHER_MEMORY_SHARPEN`, `core/agent/experience.py` & `exemplars.py`): +0.25 exact mypy/ruff error-code boost + redundant avoid-rule deduplication.
- Live Batch 24-26 7-day telemetry (`ETHER_LEARN_STATS_V2`, `core/agent/learn_stats.py` & `outcome.py`): `dup_share_7d`, `pregate_repair_7d`, `test_growth_7d`, `spec_drift_blocked`.
- See `docs/BATCH26.md` and `docs/results/batch26/replay.json`.

## Batch 27 (shipped)
- Rich `HTTPError` diagnostics + bounded Ollama self-healing (`ETHER_OLLAMA_HEAL`, `core/agent/ollama_heal.py`): HTTP status + sanitized body snippet logged on every infra error; reduced-ctx retry + rate-limited hidden Ollama restart.
- Poison-goal infra backoff & rotation (`ETHER_INFRA_BACKOFF`, `core/agent/infra_backoff.py`): exponential cooldown after 2 consecutive infra errors + 1-goal rotation inside `sota.run()`.
- Memory-safe `host_selfcheck` (`ETHER_SELFCHECK_LIGHT`, `scripts/host_selfcheck.py`): short-lived hidden subprocess releases 100% of module RAM + automatic AST fallback on `MemoryError`.
- Bandit-seeded `route_ledger` + duplicate-reply temperature escape (`ETHER_ROUTE_LEDGER_SEED`, `ETHER_ROUTE_RETIRE_N=150`, `ETHER_DUP_TEMP_ESCAPE`): retires `sbfl` (0/659), `test_import` (0/243), and `variant` (0/209) immediately; breaks T=0.0 duplicate-reply loops.
- See `docs/BATCH27.md` and `docs/results/batch27/replay.json`.

## Batch 28 (shipped)
- `gems/rose_quartz/burst.py` restore + AST Structural Gate V2 (`ETHER_STRUCT_GATE_V2`, `core/agent/keep_guard.py`): rejects signature drift, dummy parameter-name string-literal call stand-ins, and 1-statement stateful/logic stubbing even on short functions (blocks both historical `f6a3e64f6a` and `03704c46bd` edits).
- Autonomous supply growth + capability-epoch refresh (`ETHER_SUPPLY_AUTOGROW`, `ETHER_QUEUE_EPOCH_REFRESH`, `ETHER_CAPABILITY_EPOCH=28`): expands crisp single-function Ruff rules (`lint_ext` 3 -> 74, +71 net new selectable goals), bypasses scout dry-cooldown on starvation (300 s min), and selectively reopens up to 12 old-epoch exhausted `lint`/`type_check` goals once per epoch.
- `test_growth` mutant & context fix (`ETHER_GROW_MUTANT_FIX`, `core/agent/test_growth.py`): fair per-symbol `referenced_context` slicing, `>=2` compiled mutant verification (28 viable candidates), and early `target_mutants` telemetry.
- Prompt-level failed-diff avoidance (`ETHER_DUP_AVOID_DIFF`, `core/agent/sampling.py`, `sota.py`, `outcome.py`, `experience.py`): strictly budgeted (<=350 chars) `PREVIOUS FAILED ATTEMPTS (DO NOT REPEAT)` diff+reason injection + generic `experience.avoid` boilerplate deduplication.
- See `docs/BATCH28.md` and `docs/results/batch28/replay.json`.

## Batch 29 (shipped)
- Adaptive exemplar relevance gate (`ETHER_MEMORY_STRICT_MATCH`, `ETHER_MEMORY_MIN_SCORE=0.35`, `core/agent/experience.py`): drops cross-route, mismatched-rule, and zero-overlap exemplars (**83.3% noise drop rate** on replay) so 4B prompts see only high-relevance matches.
- AST-guided `type_check` context framing (`ETHER_TYPE_AST_CONTEXT`, `ETHER_TYPE_AST_CHARS=450`, `core/agent/agentic_ctx.py` & `goal_source.py`): injects compact scope annotations, callee return signatures, and class/TypedDict fields (**9/9 live mypy targets hit**, avg **154.1 chars**).
- Grounded `test_growth` runtime oracle probing (`ETHER_GROW_ORACLE_PROBE`, `ETHER_GROW_ORACLE_CHARS=320`, `core/agent/test_growth.py`): safe, read-only, 1-shot windowless subprocess probe injects verified runtime examples (**12/12 live candidates hit**, avg **142.3 chars**; unsafe I/O skipped) under the unchanged 50% mutation-kill gate.
- Surgical error-line localization (`ETHER_LOCALIZE_ERROR_SPAN`, `core/agent/goal_source.py`): prompt-only `# <-- TARGET ERROR: <code>` marker + 1-line surgical instruction (**3/3 hits**, avg **83.7 chars** overhead, defensively stripped on extract).
- See `docs/BATCH29.md` and `docs/results/batch29/replay.json`.

## Batch 30 (shipped)
- Safe automatic `typing` import injection (`ETHER_TYPING_IMPORT_AUTO`, `core/agent/typing_imports.py` & `sota.py`): AST scope-aware injection/extension of allowlisted `typing` imports before `keep_guard.structural` and gate (**4/4** real repo files resolved & struct-clean).
- Branch-covering `test_growth` oracle synthesis V2 (`ETHER_GROW_ORACLE_V2`, `core/agent/test_growth.py`): mines AST branch constants, referenced module-level dicts/sets, numeric boundaries, bidirectional composite delimiter keys, and prioritizes distinct return values (**10 -> 16** distinct outputs across 6 live targets).
- Per-epoch, per-rule-family, and per-flag live attribution rollup (`ETHER_FLAG_ATTRIBUTION`, `core/agent/attribution.py` & `outcome.py`): stamps compact `caps` on trajectories and publishes `attribution` in `artifacts/learning_summary.json`, plus bumped `ETHER_CAPABILITY_EPOCH` 28 -> 30.
- Self-healing `medic_hb_*` & `gem_energy_publish_*` auto-prune (`ETHER_JOBS_PRUNE_MEDIC`, `core/agent/jobs_prune.py`): archives `medic_hb_*` on alive, fresh `app_alive.json`, or age >= 300 s and keeps at most 1 newest `gem_energy_publish_*`.
- See `docs/BATCH30.md` and `docs/results/batch30/replay.json`.

## Batch 31 (shipped)

Self-repair first: 14 harmful retained keeps found (10 of 21 since Batch 30) and restored; calibrated refactor guard
(0/1,491 correct ruff fixes rejected, 14/14 harmful rejected) + repair ledger (blocked goals, purged exemplar memory,
per-pass re-audit). Corrected Batch 30 live keep rate ~2.0%, not 4.04%. Self-replenishing reserve lint tiers
(85 + 1,396 goals), heartbeat sync fix, grow supply fix + provenance probes (hinted_arms 1 -> 6) + gated
oracle-synthesized characterization tests (6/10 offline), rule hints, duplicate escalation, and the closed-loop
strategy lab (one-knob live A/B, promote / watch / roll back). Epoch 31. docs/BATCH31.md.

Next: read strategy_lab + attribution.by_lab once the 1650 has ~80 eligible attempts per experiment; shift type_check
share toward routes with verified yield; make model-written tests pass (start from the synthesized ones as exemplars).

### Batch 32 (shipped 2026-12-30, epoch 32)
- Yield-weighted dynamic route budget (`ETHER_ROUTE_YIELD_BUDGET=1`): subtracts harmful keeps from route yield, tightens prior, caps proven low-yield routes at 35% when higher-yield routes are runnable (+8.4% expected verified kph in replay).
- Grounded 1-shot test exemplars + surgical pytest assertion repair (`ETHER_GROW_MODEL_EXEMPLARS=1`) to push model-written `test_growth` keep rate higher while keeping `model` vs `oracle_synth` strictly separated.
- Live auto-block exemplar disk purge (`ETHER_REPAIR_AUTO_BLOCK=1`) + bounded sequential early-stopping in `strategy_lab` (`ETHER_LAB_SEQUENTIAL=1`) with expanded safe experiment queue.
- AST/error-extracted mypy micro-hints + pre-gate `# type: ignore` / stub sanity check (`ETHER_TYPE_MICRO_HINTS=1`).
