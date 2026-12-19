# Batch 26 — Safe Dynamic Baseline Caching, 2-File `type_check` Edits, Error-Code Memory Sharpening & Batch 24–26 Telemetry

Batch 26 builds directly on Batch 25 (cross-file context, fast pre-gate static self-repair, spec-drift triage, CPU/GPU overlap prefetch) with 4 high-leverage pillars, every one behind a code-default-off flag enabled in `config/host_defaults.json` and under the unchanged honest gate:

## 1. Safe Baseline Caching for Script-Run / Glob / Dynamic Test Files (`ETHER_BASELINE_DYNAMIC_CACHE`)
- `core/agent/gate_stages.py` (`dynamic_cache_on()`, `_dynamic_deps()`, `file_key()`):
  - Previously, 15 of 330 `tests/test_*.py` files were marked `uncertain` by `impact.graph()` (dynamic `importlib`, `subprocess`, or repo globbing) and bypassed the per-file baseline cache on every attempt.
  - When `ETHER_BASELINE_DYNAMIC_CACHE=1`, `file_key()` scans the test file for live-network or live-artifact blockers (`http://`, `https://`, `ollama`, `urllib`, `requests.`, `socket.`, `artifacts/learning_summary`, `artifacts/supervisor`, `artifacts/host_main`). Tests containing any blocker remain strictly uncacheable.
  - Deterministic dynamic tests have every referenced repo subtree (`core/`, `scripts/`, `docs/`, `config/`, `gems/`) fingerprinted by sorted `(relpath, mtime_ns, size, sha1)` into `file_key`, guaranteeing immediate invalidation on any referenced file change (0 false hits).
- **Measured replay (`docs/results/batch26/replay.json`):** **8 of 15 (53.3%)** previously uncertain test files become safely cacheable, lifting total baseline cache coverage from **315/330 (95.5%) → 323/330 (97.9%)**, while keeping all 7 network/ollama tests uncacheable.

## 2. Coordinated 2-File `type_check` Edits (`ETHER_CROSS_FILE_TYPE_FIX`)
- New `core/agent/cross_file_type.py` wired into `core/agent/goal_source.py` and `core/agent/sota.py`:
  - For `type_check` (`mypy`) goals on cross-file signature codes (`arg-type`, `attr-defined`, `call-arg`, `union-attr`, `assignment`), `callee_target()` resolves at most **1** local non-protected callee function in another repo module (never `tests/`, never protected files).
  - `prompt_hint()` offers an optional `# FILE: <rel>` 2-file format that remains 100% backward-compatible with single-file replies.
  - `extract_two()` + `apply_two()` apply 1 or 2 edits atomically (rolling back all files on any syntax/apply error), verify `secondary_mypy_clean()` (0 mypy errors and 0 added silencers on the secondary file), pass `allowed_files` to `tree.violations()` and `_promote()`, and run the full unchanged honest regression gate.

## 3. Error-Code-Matched Memory & Exemplar Sharpening (`ETHER_MEMORY_SHARPEN`)
- `core/agent/exemplars.py` now records `"rule": goal.get("rule")` on newly kept exemplars.
- `core/agent/experience.py` (`sharpen_on()`, `error_code_of()`, `score()`, `avoid()`):
  - Extracts canonical mypy/ruff error codes from either `rule` or `id` prefix (retroactive on all existing exemplars).
  - Adds a `+0.25` exact error-code match bonus in `experience.score()` so `arg-type` retrieves kept `arg-type` diffs first and `B905` retrieves `B905` diffs first, falling back to route/file/token similarity.
  - Deduplicates redundant `"repeated"` avoid-rules in `experience.avoid()` so the 4B gets higher-signal guidance in fewer tokens.
- **Measured replay:** Top-1 exact error-code match precision rises from **0/16 (0.0%) → 16/16 (100.0%)** on the 16-query mypy/ruff benchmark.

## 4. Live Batch 24–26 Telemetry in `learn_stats.py` (`ETHER_LEARN_STATS_V2`)
- `core/agent/outcome.py` persists compact boolean flags `pregate_repair` and `grow_retried` on trajectory rows when truthy.
- `core/agent/learn_stats.py` (`v2_on()`, `v2_window()`) adds 4 compact 7-day telemetry fields to `learning_summary.json` `learn_stats`: `dup_share_7d`, `pregate_repair_7d`, `test_growth_7d`, and `spec_drift_blocked`.
