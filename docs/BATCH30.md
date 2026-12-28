# Batch 30 — Typing Import Auto-Injection, Branch-Covering Oracle V2, Live Flag Attribution & Self-Healing Job Prune

Shipped on `origin/main` (Dec 28, 2026). Keeps single-writer (`host_main.py` under `host_supervisor.py`), honest gate (0/1 reward, 0 regressions), GTX 1650 / `qwen3.5:4b`, and windowless Windows spawns (`core/winhide.py`) intact.

All 4 new flags default OFF in code, are enabled in `config/host_defaults.json` (93 -> 97 flags, `ETHER_CAPABILITY_EPOCH` 28 -> 30), and are documented in `docs/FLAGS.md`.

## Pillars & Replay Results (`docs/results/batch30/replay.json`)

1. **Safe Automatic `typing` Import Injection (`ETHER_TYPING_IMPORT_AUTO=1`, `core/agent/typing_imports.py`, `core/agent/sota.py`):**
   - AST scope-aware scan detects unbound references to allowlisted standard `typing` symbols (`Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple, Union`) and cleanly extends an existing top-level `from typing import ...` or inserts one after module docstring / `from __future__ import ...`.
   - Wired into both single-file and multi-file candidate patch paths BEFORE `pillars.pregate`, `_lsp_pregate`, `keep_guard.structural`, and the gate run.
   - **Replay:** **4/4** real repo files resolved to 0 missing names and passed `keep_guard.structural`.

2. **Branch-Covering `test_growth` Oracle Synthesis V2 (`ETHER_GROW_ORACLE_V2=1`, `core/agent/test_growth.py`):**
   - Mines branch string/numeric literals from the function AST (`==`, `!=`, `in`, `.startswith`, `.endswith`, numeric boundaries `[K-1, K, K+1]`), referenced module-level constant dicts/sets/tuples via safe `ast.literal_eval`, bidirectional composite delimiter keys (`a|b` and `b|a`), and multi-argument pairings (up to 10 probes inside the single 3 s windowless subprocess).
   - Deduplicates identical return representations first so the up to 4 injected examples cover distinct branches.
   - **Replay:** Across 6 live `test_growth` targets, distinct observed outputs jumped **10 -> 16 (+6)**.

3. **Per-Epoch & Per-Flag Live Attribution Rollup (`ETHER_FLAG_ATTRIBUTION=1`, `core/agent/attribution.py`, `core/agent/outcome.py`):**
   - Stamps a compact `caps` snapshot (`epoch`, active Batch 28–30 `flags`, low-cardinality `rule_family`) onto each trajectory row.
   - Publishes an `attribution` block (`by_epoch`, `by_rule_family`, `by_flag`) in `artifacts/learning_summary.json` reporting `attempts`, `kept`, `keep_rate`, and `gate_reached`.
   - **Replay:** Compact **636-byte** rollup cleanly separating epochs, rule families, and active flags.

4. **Self-Healing `medic_hb_*` & `gem_energy_publish_*` Auto-Prune (`ETHER_JOBS_PRUNE_MEDIC=1`, `core/agent/jobs_prune.py`):**
   - Auto-archives pending `medic_hb_*.json` jobs when `alive=True`, when a fresh `artifacts/app_alive.json` exists, or when older than `ETHER_JOBS_PRUNE_MEDIC_AGE_S` (300 s), while keeping at most 1 newest `gem_energy_publish_*.json`.
   - Archived `artifacts/jobs/pending/medic_hb_20261228_231404.json` to `artifacts/jobs/done/`.
   - **Replay:** Archived **2** stale `medic_hb_*` + **1** superseded `gem_energy_publish_*` even with `alive=False`, leaving `pending_left: 1`.
