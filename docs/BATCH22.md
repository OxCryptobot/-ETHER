# Batch 22 — Routing Split, SBFL Retirement, Per-File Baseline Cache, and Supervisor Self-Healing

## Live Diagnostics Baseline (Origin `9cd0a02369`, Dec 12, 2026 8:31 AM COT)
- **Host:** `host_supervisor` restarted at 8:31:02 AM COT (pid 1920, cycle 0, health ok, Ollama up) after a ~57-hour gap from Dec 9 11:45 PM COT.
- **Learning (`learning_summary.json`, Dec 9 11:45 PM COT):** 16 kept / 1,141 real graded attempts (1.40%; 0.179 keeps/GPU-h across 89.2 GPU-h). Last 24 h before stall: 5 / 191 (2.62%, 38% revert rate).
- **By route:** `type_check` 4/60 (6.7%, best), `test_import` 7/291, `lint` 2/77, `frame` 1/166, `import_error` 1/4, `test_growth` 1/7, `sbfl` 0/495, `variant` 0/25, `test_import_assign` 0/16.
- **Memory A/B:** `mem` 2/51 (3.9%) vs `ctl` 2/68 (2.9%), P(mem better) = 0.63.
- **Medians:** model 33.6 s, gate 15.4 s, full baseline 180.5 s (25 runs), attempt 58.5 s.
- **Queue:** 126 open, 7 selectable (42 exhausted, 77 route-throttled; 84 runnable if routes had budget).

## Root Causes Addressed
1. **Host stall (Dec 9 11:45 PM → Dec 12 8:31 AM):** On Windows, `subprocess.run(timeout, capture_output)` kills only the child and can hang waiting on grandchild pipe handles; the 5-minute scheduled task then exits on the OS lock while the old holder lives. Meanwhile, external `medic_hb` commits only queue jobs and cannot restart a dead supervisor.
2. **Routing bug (`type_check` starved under `lint`):** `mypy` goals had `kind="lint"` and `via="type_check"`, so `route_of()` bucketed them into `lint` while outcomes logged under `type_check`. The highest-yield route received 0% share in route-share allocation.
3. **SBFL 0/495:** 61 of the 68 known failures are assertions inside test bodies with only 1 non-test source frame (`docs/results/batch22/known_failures_class.json`). SBFL kept burning its 5% minimum share on stale test-spec drift while causing regressions.
4. **Baseline cache invalidation:** Keying the baseline cache on the whole code tree + exact suite list meant every keep or per-goal suite change missed the cache.
5. **Stale lifetime filler metric:** `filler_rate` (0.7288) reflected retired legacy `describe_*` keeps rather than recent real activity (`filler_rate_real` = 0.0).

## Changes (All Behind Off-Switches in `docs/FLAGS.md`, Enabled in `config/host_defaults.json`)
- **Supervisor self-healing (`scripts/host_supervisor.py`):**
  - `ETHER_PASS_TREEKILL`: removes pipe deadlocks and kills the full process tree on timeout (windowless via `core/winhide.py`).
  - `ETHER_SUP_WATCHDOG`: kills a stuck pass tree after 3,600 s with no progress, exits 75 for task restart, and records down gaps + OS reboot detection in `supervisor.json`.
  - `ETHER_SUP_TAKEOVER`: allows a new supervisor instance to terminate a lock holder whose heartbeat is older than 5,400 s (windowless).
- **Route split & retirement (`core/agent/goal_source.py`):**
  - `ETHER_ROUTE_TYPE_SPLIT`: gives `type_check` its own route instead of bucketing under `lint`.
  - `ETHER_ROUTE_RETIRE`: retires any route with >= 300 graded attempts and 0 keeps (1 probe per 200 other attempts) and stops creating new `sbfl` goals.
- **Per-file baseline cache (`core/agent/gate_stages.py`):**
  - `ETHER_BASELINE_FILE_CACHE`: caches passing baseline test files keyed on each test file's import closure, `conftest.py`, pytest config, and `config/`. Only all-pass files are reused, preserving honest gate strictness.
- **Adaptive memory A/B (`core/agent/experience.py`):**
  - `ETHER_MEMORY_AB_ADAPT`: shifts split to 80/20 once one arm reaches P >= 0.95.
- **Learning stats (`core/agent/learn_stats.py`, `core/agent/outcome.py`):**
  - `ETHER_LEARN_STATS`: adds P(mem better), 7-day filler rates, and route-retirement reporting to `learning_summary.json`.

## Measured Offline Gains (`scripts/batch22_replay.py`, `docs/results/batch22/replay.json`)
- **Routing replay:** expected keeps/GPU-h rises from **1.295 → 1.565 (+21%)** (`type_check` share 0% → 19.8%, `sbfl` share 7.2% → 0%).
- **Per-file baseline cache:** 10 of 14 files reused after an unrelated keep with 100% status parity (87 s → 76 s; remaining cost is 3 script-running/tree-scanning uncacheable test files).
- **Memory A/B:** stays 50/50 until statistical significance (~1,800 attempts/arm at current rates).
