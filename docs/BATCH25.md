# Batch 25 — Cross-File Agentic Context, Pre-Gate Static Self-Repair, Spec-Drift Triage, CPU/GPU Overlap & Pending-Job Hygiene

## Starting state (origin `0b70a994b3`, Dec 18, 2026 10:05 PM COT)
- Batch 24 landed at 10:05 PM COT; host's next ~30 min cycle pulls it unattended.
- Remaining top bottlenecks from live diagnostics:
  1. `test_import` at 1/413 (0.24 %) because **61 of the 68** known failures are 0-source-frame `AssertionError`s inside test bodies (stale spec assertions).
  2. 4B edits on `type_check` / `lint` goals had no visibility into signatures of imported local symbols in other repo modules, and went straight into the 11–30 s pytest gate even when single-file `mypy`/`ruff` still reported the exact error.
  3. Per-attempt CPU prep ran sequentially before each 36 s GPU call.
  4. 106 historical `medic_hb_*` / superseded `gem_energy_publish_*` files remained git-tracked in `artifacts/jobs/pending/`, causing supervisor reconcile to restore them after `jobs_prune`.

## Changes (all behind off-switches in `docs/FLAGS.md`, enabled in `config/host_defaults.json`; honest gate unchanged)
- **`ETHER_AGENTIC_CONTEXT`** (`core/agent/agentic_ctx.py`, `goal_source.build_prompt`): parses the target file's local repo imports, finds imported symbols/module-attributes referenced by the target function or error message, and injects compact function/class signatures from those local files (capped to `ETHER_AGENTIC_CONTEXT_CHARS=900`, cached in-process by file mtime+size).
- **`ETHER_PREGATE_REPAIR`** (`core/agent/agentic_ctx.py`, `core/agent/sota.py`): for `lint`/`type_check` goals, runs cheap single-file `mypy`/`ruff` after `apply_edit` and BEFORE pytest; if the target error remains (or a silencer was added), reverts the scratch tree and gives the model 1 bounded self-repair call with the exact 1–3 line diagnostic. Still 1 model call at a time; still gated by the unchanged honest gate.
- **`ETHER_SPEC_DRIFT_TRIAGE`** (`core/agent/spec_drift.py`, `goal_source.classify_failure` & `_blocked`): classifies 0-source-frame test-body `AssertionError`s as `spec_drift` (never flagging runtime crashes or failures with >= 1 repo source frame), dropping them at scan time and blocking existing open `test_import` spec-drift goals.
- **`ETHER_CPU_GPU_OVERLAP`** (`core/agent/prefetch.py`, `core/agent/sota.py`): single daemon thread performs strictly read-only CPU prefetch (next goal lookup, AST signature cache warm, file hash warm) while Ollama runs on the GPU. Zero writes, zero model calls.
- **Tracked `artifacts/jobs/pending` hygiene:** removed 64 stale `medic_hb_*` and 42 superseded `gem_energy_publish_*` tracked files (keeping `.gitkeep` and `gem_energy_publish_20261218.json`).

## Measured (offline replay, `scripts/batch25_replay.py` -> `docs/results/batch25/replay.json`)
| item | before | after |
|---|---|---|
| spec-drift triage on the 68 tracked known failures | 68 all eligible for `test_import` (1/413 live) | **61/68 (89.7 %) filtered as `spec_drift`**; all 7 real failures (6 runtime crashes + 1 source-frame) preserved |
| pre-gate fast static check latency (ruff sample) | 11.5 s median pytest gate on broken lint edits | **0.01 s** pre-gate catch (**~11.49 s saved per caught fail** + 1-shot repair) |
| cross-file local signatures on live `type_check` pool | 0 % cross-file signatures | **11/45 (24.4 %) enriched** (median 205 chars) |
| read-only CPU/GPU overlap prefetch | sequential before GPU | background thread warms next goal + AST sig cache + file hashes during 36 s GPU call |
| tracked `artifacts/jobs/pending/` files | 108 files (restored every reconcile) | **2 files** (106 stale/superseded removed) |

## Verification
- `tests/test_batch25.py`: unit tests for cross-file context, pre-gate repair (mypy + ruff + silencer), spec-drift triage (drop + block + runtime-crash preservation), CPU/GPU overlap prefetch, pending-job hygiene, and flags/defaults/docs.
- Full suite in `/workspace/ether-venv` + `scripts/known_failures.py`: 0 new failures beyond the 68 tracked known failures.
- Ruff E/F (ignoring E501, E402) on changed/new files: 0 new findings.

## Next (Batch 26)
1. Measure live Batch 24 + Batch 25 impact: `dup_share` drop, `test_growth` conversion, `test_import` yield after spec-drift filtering, and `pregate_repair` keep rate.
2. Monitor `memory_ab` (`P = 0.8155` -> auto-shifts to 80/20 at `P >= 0.95`).
3. Multi-hunk / cross-file coordinated edit support for `type_check` goals where fixing a signature mismatch requires updating both caller and callee.
4. Make script-run / glob "uncertain" test files safely cacheable in the per-file baseline cache.
