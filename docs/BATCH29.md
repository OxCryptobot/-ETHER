# Batch 29 — Adaptive Exemplar Relevance Gate, AST Type Context, Grounded Test-Growth Oracle Probe, Surgical Error-Line Localization

Evidence baseline (Dec 28, 2026 evening live 1650 host artifacts, commit `a53aa93488`):
- Host online: 1650 rebooted and resumed at 5:02 PM COT (`97bfdfc630`), supervisor cycle 3 finished at 5:25 PM COT and pushed `a53aa93488` at 5:32:59 PM COT (just 99 s after Batch 28 `cf4552f782` landed on `origin/main`; cycle 4 pulls Batch 28 unattended).
- Rolling learning (pre-Batch 28): 28 keeps / 1,263 attempts (2.22%); all keeps from `lint` (15/144) and `type_check` (13/689).
- `memory_ab`: `mem` 13/539 (2.41%, target_pass 6.31%) vs `ctl` 15/677 (2.22%, target_pass 5.02%) — low-relevance cross-route / mismatched-rule exemplars were still diluting 4B prompts.
- `type_check`: largest failure cluster remained `call-arg` / `return-value` / `union-attr` / `attr-defined` where 4B lacked local scope annotations, callee return types, and class fields.
- `test_growth`: 0/47 live keeps prior to Batch 28 because 4B had to guess exact runtime return values from static source alone.

## Pillars Shipped (all flags default OFF in code, ON in `config/host_defaults.json`)

### Pillar 1 — Adaptive Exemplar Relevance Gate (`ETHER_MEMORY_STRICT_MATCH=1`, `ETHER_MEMORY_MIN_SCORE=0.35`)
- Added `strict_match_on()`, `min_score()`, and `LAST_FILTER_STATS` in `core/agent/experience.py`.
- Filters out cross-route exemplars, mismatched rule/error-code exemplars (e.g. `F841` on a `SIM103` goal), zero-token-overlap noise, and low-relevance scores below `ETHER_MEMORY_MIN_SCORE` while preserving exact rule/code matches first.
- **Replay (`docs/results/batch29/replay.json`)**: **83.3% noise drop rate** (10/12 noisy candidates dropped: 7 cross-route, 2 mismatched code, 1 low-overlap; loose 6 -> strict 2 exact matches).

### Pillar 2 — AST-Guided `type_check` Context Framing (`ETHER_TYPE_AST_CONTEXT=1`, `ETHER_TYPE_AST_CHARS=450`)
- Added `type_ast_context()` in `core/agent/agentic_ctx.py` and wired it into `core/agent/goal_source.py::build_prompt()`.
- Parses the target file + error line and extracts (a) enclosing parameter/return/local annotations, (b) signatures & return types of local/imported callees on or near the error line, and (c) class/dataclass/TypedDict fields & methods named in the error or annotations, strictly capped to `<= 450` chars.
- **Replay**: **9/9 live mypy targets hit (100%)**, avg **154.1 chars** (max **329**).

### Pillar 3 — Grounded `test_growth` Runtime Oracle Probing (`ETHER_GROW_ORACLE_PROBE=1`, `ETHER_GROW_ORACLE_CHARS=320`)
- Added `_is_safe_to_probe()`, `_synthesize_inputs()`, and `probe_oracle()` in `core/agent/test_growth.py`, wired into `test_growth.prompt()`.
- Verifies target purity via AST (skips file I/O, subprocess, network, os mutators, generators, global writes, live handle params), synthesizes up to 6 AST-guided inputs, runs a single 3s **windowless** subprocess (`core.winhide.hidden_kwargs`), and injects up to 4 verified runtime examples (`<= 320` chars) while keeping the 3x stability + 50% mutation-kill honest gate unchanged.
- **Replay**: **12/12 real `test_growth` candidates yielded verified runtime examples (100%)**, avg **142.3 chars** (max **227**); unsafe I/O functions skipped cleanly.

### Pillar 4 — Surgical Error-Line Localization (`ETHER_LOCALIZE_ERROR_SPAN=1`)
- Added `localize_snippet()` in `core/agent/goal_source.py` and wired it into `build_prompt()` for `lint` and `type_check` goals.
- Appends a prompt-only inline `# <-- TARGET ERROR: <code>` marker on the exact offending line plus a 1-line surgical instruction, and defensively strips any echoed marker in `extract_function()`.
- **Replay**: **3/3 live targets hit (100%)**, avg **83.7 chars** overhead.
