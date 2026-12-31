# ETHER writer flags (batches 2–10)

One table for every environment flag added or changed in batches 2–10 (branch `ether-batch10` on top of
`ether-batch9-gaps`; batch 9 is live on `origin/main`). Defaults are the code's defaults: a flag you do not set keeps
the safe choice. Set flags in the host environment that `scripts\host.cmd start` inherits (user
environment variables on the 1650), then restart the supervisor.

Legend: **on/off** = default; *gate* = only makes the honest gate stricter (default-on is allowed);
*outcome* = can change which edits are tried or kept (default = batch 8 behaviour).

| Flag | Default | Batch | Kind | What it does |
|---|---|---|---|---|
| `ETHER_GOAL_SOURCE` | `1` | 2 | outcome | Real goals from failing tests + lint (`0` = legacy ladder only). |
| `ETHER_GOAL_GUARD` | `1` | 2 | gate | Goal-quality guard: filler, constant tests, spoilers, protected targets are refused. |
| `ETHER_SOTA_LEGACY` | unset | 2 | outcome | `1` brings the retired legacy ladder back. |
| `ETHER_REFACTOR` | `0` | 2/6 | outcome | Rule-based refactor goals (remove_filler, dead_code, dedent_snippet, state_writer). |
| `ETHER_GOAL_SCAN` / `_S` / `_FILES` | `1` / `900` / `8` | 2 | outcome | Refresh one shard of the failing-test index every 900 s or when dry. |
| `ETHER_REAL_PER_TICK` | `2` | 2 | outcome | Max real-goal attempts per writer pass. |
| `ETHER_GUARD_SUITE` | unset | 2 | gate | `full` = run the whole suite as the regression guard (slow on the 1650). |
| `ETHER_EDIT_CONSTANTS` | `1` | 3 | outcome | Edits may replace/add module-level assignments with the function. |
| `ETHER_SBFL` | `1` | 3 | outcome | Spectrum fault localisation during scans. |
| `ETHER_SBFL_RANK` | `b5` | 5 | outcome | SBFL ranking (b5 resolves dispatchers to the handler reached). |
| `ETHER_SOTA_EXPLORE` | unset | 3/4 | outcome | Real goals explore arms unless `0`; legacy only if `1`. `0` turns learning-by-exploration off (training-wheels conflict, owner decision). |
| `ETHER_BANDIT` | `thompson` | 4 | outcome | Arm selector (`thompson`, `ucb1`, `eps`, ...). |
| `ETHER_BANDIT_ARMS` | REAL_ARMS | 4 | outcome | Comma list of arms. |
| `ETHER_BANDIT_GAMMA` | `1.0` | 4 | outcome | Discount for non-stationary arms (e.g. `0.98`). |
| `ETHER_BANDIT_COST` | `0` | 4 | outcome | Pick by pass rate per GPU-second. |
| `ETHER_BANDIT_FACTORED` | `0` | 4 | outcome | Factored arms (`f:` prefix). |
| `ETHER_PROMOTE_RULE` | `posterior` | 4 | outcome | Arm promotion rule. |
| `ETHER_NEURO_ES` | `0` | 4 | outcome | Evolution-strategy arm proposals (never promotes by itself). |
| `ETHER_MULTI_EDIT` | `0` | 5 | outcome | Transactional multi-target edits (<= 3 places, FileTx all-or-nothing). |
| `ETHER_NUM_CTX` | `4096` | 5 | budget | Ollama context window (GTX 1650 + qwen3.5:4b). |
| `ETHER_REPLY_MAX` | `768` | 5 | budget | Reply token cap. |
| `ETHER_SMOKE` / `ETHER_SMOKE_TIMEOUT_S` | `1` / `300` | 5 | safety | Post-pull smoke test in the supervisor. |
| `ETHER_PULL_ROLLBACK` | `0` | 5 | safety | On a failed smoke, local `reset --keep` to the last good commit + pin. |
| `ETHER_IDLE_MAX_S` | `900` | 5 | budget | Cap for the empty-queue backoff. |
| `ETHER_SPAN_EDIT` | `1` | 6 | outcome | Span goals (marked window) for too-large targets. |
| `ETHER_EXEMPLARS` | `0` | 7 | outcome | `record` = store gate-kept diffs (never injected); `1` = also the `exemplar` arm. |
| `ETHER_SAMPLE_TEMP` | unset | 8 | outcome | Try-indexed temperature, e.g. `0,0.7` (turn on only if duplicate replies >= 15%). |
| `ETHER_DEDUP_REPLY` | `0` | 8 | outcome | Skip a reply the gate already reverted on the same file state. |
| `ETHER_GATE_SANDBOX` | **`1`** | 9 | gate | Gate/scan pytest runs in a synced copy outside the repo; tamper beyond the baseline = reject. `0` = in place (env still scrubbed). |
| `ETHER_GATE_SANDBOX_DIR` | tempdir/ether_gate | 9 | infra | Where sandbox copies live (never inside the repo). |
| `ETHER_GATE_TIMEOUT_S` | `180` | 9 | gate | Per-run pytest timeout; a timed-out baseline aborts the attempt, a timed-out after-run is never a pass. |
| `ETHER_GUARD_TRANSITIVE` | **`1`** | 9 | gate | Guard adds transitive importers + a fixed sample (`0` = batch 8 selection). |
| `ETHER_GUARD_DEPTH` | `2` | 9 | gate | Import hops for transitive selection. |
| `ETHER_GUARD_MAX_AFFECTED` | `10` | 9 | gate/budget | Max importer test files in the guard. |
| `ETHER_GUARD_SAMPLE` / `ETHER_GUARD_SAMPLE_MAX_BYTES` | `3` / `24000` | 9 | gate/budget | Fixed per-goal random sample of small test files. |
| `ETHER_HEALTH_PULL_FAILING` | `3` | 9 | health | Consecutive failed pulls before health = failing. |
| `ETHER_HEALTH_SOTA_STALE_S` | `21600` | 9 | health | No learning attempt for this long = degraded. |
| `ETHER_HEALTH_HOST_STALE_S` | `7200` | 9 | health | host_main.json older than this = degraded (supervisor view). |
| `ETHER_PUBLISH_MIN_S` | **`1800`** (was 300) | 5/9 | telemetry | Heartbeat-only commits at most every 30 min; kept code still urgent. |
| `ETHER_PUBLISH_PATHS` | unset | 9 | telemetry | `legacy` = batch 8 publish list (minus exe_*) for debugging. |
| `ETHER_PLANTED_GOALS` | `0` | 9 | outcome | When the real pool is dry, attempt validated planted bugs in a scratch copy (never published). |
| `ETHER_PLANTED_CANDIDATES` | `4` | 9 | budget | Candidate bugs validated per generation round. |
| `ETHER_PLANTED_DIR` | tempdir/ether_planted | 9 | infra | Scratch workspace for planted goals (never inside the repo). |
| `ETHER_GOAL_LIVE_ONLY` | `0` | 9 | outcome | Drop real goals (and new seeds) whose target the writer never imports (35 of the 56 failing-test seed goals). |
| `ETHER_GEM_PREGATE` | `0` | 9 | outcome | Black Tourmaline (security gem) rejects an edit that adds subprocess/os.system/eval/exec/`__import__`/socket/rmtree/import_module to the goal file before the gate runs (restored, reward as any failed reply). Can only reject. |
| `ETHER_DASHBOARD_WRITE` + `ETHER_DASHBOARD_TOKEN` | unset | 9 | security | Retired dashboard refuses all writes unless both are set (token >= 16 chars, localhost only). |
| `ETHER_GATE_TIMEOUT_SCALE` | `1` | 10.0 | gate/budget | Gate/baseline timeout = max(`ETHER_GATE_TIMEOUT_S`, margin x measured secs per test file x files) x 1.5 per earlier baseline abort of the goal. `0` = fixed 180 s (batch 9). Measurements: `artifacts/gate_timing.json`. |
| `ETHER_GATE_TIMEOUT_MARGIN` / `ETHER_GATE_TIMEOUT_MAX_S` | `2.0` / `900` | 10.0 | gate/budget | Safety margin over the measured time; hard cap per pytest run. |
| `ETHER_ABORT_BACKOFF_S` / `ETHER_ABORT_MAX` | `1800` / `6` | 10.0 | outcome | A baseline that cannot run (timeout, sandbox error, no results) spends no try; the goal waits 1800 s x 2^(n-1) (max 24 h) and is parked after 6 aborts (shown in health). |
| `ETHER_GUARD_TRIM` | `1` | 10.0 | gate/budget | After a baseline abort the goal's guard keeps its test file + direct importers and halves the transitive/smoke/sample extras per abort. `0` = never trim. |
| `ETHER_GOAL_RETRY_S` / `ETHER_GOAL_MAX_ROUNDS` | `172800` / `2` | 10.0 | outcome | An exhausted goal (MAX_TRIES, or its SBFL cluster at MAX_TARGET_TRIES) gets a fresh round after 48 h x 2^round, at most 2 extra rounds. Pre-batch-10 tries carry no timestamp and are re-admitted once. `ETHER_GOAL_RETRY_S=0` = never (batch 9). |
| `ETHER_GATE_JAIL` | `auto` | 10.2 | gate | OS jail for gate/scan pytest: Linux bwrap > unshare > rlimits; Windows Job Object. `1` = required (refuse the run if no backend), `0` = off. |
| `ETHER_GATE_JAIL_MEM_MB` / `ETHER_GATE_JAIL_PROCS` / `ETHER_GATE_JAIL_CPU_S` | `4096` / `64` / from timeout | 10.2 | gate | Jail caps: address space / job memory, active processes, CPU seconds. |
| `ETHER_GATE_JAIL_NET` | `0` | 10.2 | gate | `1` lets jailed runs use the network (default: none where the backend can block it; Windows cannot). |
| `ETHER_GATE_PYTHON` | unset | 10.2 | gate | Dedicated interpreter for gate runs (pair with the optional `scripts/gate_firewall.ps1` rule). |
| `ETHER_MCP` / `ETHER_MCP_TIMEOUT_S` / `ETHER_MCP_MAX_CHARS` | `0` / `15` / `1200` | 10.3 | outcome | Read-only `mcp` skill for the model (stdio JSON-RPC client; `scripts/mcp_status_server.py` = ETHER status server). |
| `ETHER_LSP` / `ETHER_LSP_CMD` / `ETHER_LSP_TIMEOUT_S` | `0` / auto / `20` | 10.4 | outcome | Read-only `lsp` skill (diagnostics / definition / references); server: `ETHER_LSP_CMD` > pyright-langserver > pylsp > jedi-language-server. |
| `ETHER_LSP_PREGATE` | `0` | 10.4 | outcome | Reject (restore, no gate run) an edit that adds error diagnostics to the goal file. No server / timeout = skipped. Can only reject. |
| `ETHER_SWARM` | `0` | 10.5 | outcome | `0` off; `record` = shadow: the swarm's CPU critics judge the one normal reply and log `shadow_would_reject`, nothing changes; `1` = K serial proposals from the one model, screened by CPU workers in parallel, best one gated (K model calls per try). |
| `ETHER_SWARM_K` / `ETHER_SWARM_TEMP` / `ETHER_SWARM_WORKERS` / `ETHER_SWARM_LOCKFILE` | **`2`** / `0.7` / `2` / `1` | 10.5 | outcome | Candidates per try (max 4; raise to 3 only after a green K=2 A/B), temperature of candidates 2..K, CPU screen workers, cross-process `artifacts/model.lock`. |
| `ETHER_SWARM_AST` | `1` | 10.5 | outcome | Swarm/record critic: target must stay a real function (no pass / ... / NotImplementedError) and ruff F821/F811/F823 must not grow. LSP critic per candidate follows `ETHER_LSP_PREGATE`. |
| `ETHER_GOAL_SCOUTS` | `0` | 10.5 | outcome | Goal-flow scouts, no model calls: weighted round robin by source (test_import first, SBFL never starved) and a CPU refill (failing-test shard + lint) when few goals are selectable. |
| `ETHER_SCOUT_PATTERN` / `ETHER_SCOUT_MIN_SELECTABLE` / `ETHER_SCOUT_EVERY_S` / `ETHER_SCOUT_FILES` | `test_import,test_import,sbfl,import_error,test_import_assign,lint` / `3` / `600` / `16` | 10.5 | outcome | Scout order, refill threshold, refill cooldown, test files per refill shard. |

Always on in batch 9 (security, stricter only, no flag): model replies can call only `search` and
`read`; the gate rejects any diff outside the goal file (tests/ immutable) and restores every
touched path; credentials and proxies are scrubbed from every gate/scan run.

Recommended host start (Phase 0, after the batch 9 push): `ETHER_EXEMPLARS=record`; leave every
other outcome flag at its default until `first_hour_report` at +1 h and +6 h says otherwise
(dup-reply >= 15% -> `ETHER_SAMPLE_TEMP=0,0.7`; queue empty -> `ETHER_PLANTED_GOALS=1` and
`ETHER_GOAL_LIVE_ONLY=1`).

## Batch 10 rollout (docs/SWARM_DESIGN.md)

Item 0 (idle-host fix) is on by default and needs no flag. Planted goals are served only when real
`selectable` is 0 (batch 10, no flag). Measure with `first_hour_report` and `learning_summary.metrics`
(`real_kept`, `planted_kept`, `filler_rate_real`, `kept_per_gpu_hour`, `swarm_shadow`).

- **Phase A** (right after the merge): pregates `ETHER_GEM_PREGATE=1` and `ETHER_LSP_PREGATE=1` (pylsp or
  pyright in the host venv; without a server it is a no-op), dry-only planted goals `ETHER_PLANTED_GOALS=1`
  (+ `ETHER_GOAL_LIVE_ONLY=1`), scouts `ETHER_GOAL_SCOUTS=1`, `ETHER_SAMPLE_TEMP=0,0.7` and
  `ETHER_DEDUP_REPLY=1`. Optional: `ETHER_SWARM=record` (shadow critics, no extra model call). Keep
  `ETHER_EXEMPLARS=record`.
- **Phase B**: `ETHER_SWARM=1` with `ETHER_SWARM_K=2`, only after Phase A has been green for 6 hours or
  100 real attempts (queue flowing, health never "empty" with open goals, `swarm_shadow.would_reject_kept`
  = 0, kept/attempt not below the Phase A rate).
- **Kill**: turn the last flag off again if real kept per GPU-hour drops by more than 10 % against the
  previous phase (or any would-reject turns out to be a keep).

## Batch 11: the host drives itself (docs/BATCH11.md)

No flag has to be set by hand any more. `config/host_defaults.json` is read by the supervisor and by every
writer pass (`scripts/host_config.py`); a variable already in the environment wins, and
`ETHER_EXPLICIT_KEYS` (set by the host, not by people) records which keys the owner set. Defaults:
`ETHER_SELF_DRIVE=1`, `ETHER_PLANTED_GOALS=1`, `ETHER_GOAL_SCOUTS=1`, `ETHER_GOAL_LIVE_ONLY=0`,
`ETHER_GEM_PREGATE=1`, `ETHER_LSP_PREGATE=1`, `ETHER_SAMPLE_TEMP=0,0.7`, `ETHER_DEDUP_REPLY=1`,
`ETHER_SWARM=record`, `ETHER_AUTOPILOT=1`. The batch 10 advice to set `ETHER_GOAL_LIVE_ONLY=1` is withdrawn:
set user-wide it emptied the queue; remove it from the Windows user environment.

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_SELF_DRIVE` | 1 | queue self-refill ladder (`core/agent/refill.py`): widen -> readmit -> unpark -> scouts -> planted |
| `ETHER_SELF_DRIVE_WIDEN_H` | 24 | hours the live-only filter stays off once the ladder dropped it |
| `ETHER_SELF_DRIVE_EXTRA_ROUNDS` | 2 | extra readmit rounds the ladder may give exhausted goals |
| `ETHER_SELF_DRIVE_UNPARK_S` | 86400 | age before an abort-parked goal gets one more try |
| `ETHER_SELF_DRIVE_STALE_H` | 6 | goals selectable but no attempt for this long -> `stale` in self_drive |
| `ETHER_SELF_DRIVE_RESPECT_LIVE_ONLY` | 0 | 1 = never widen an owner-set `ETHER_GOAL_LIVE_ONLY=1` |
| `ETHER_DRY_STREAK` | (host) | supervisor dry streak passed to the pass (reported in self_drive) |
| `ETHER_EXPLICIT_KEYS` | (host) | keys the owner set; the autopilot / ladder never override those |
| `ETHER_HOST_DEFAULTS` | 0 | 1 = apply the committed defaults off Windows too (tests, Linux runs) |
| `ETHER_PULL_RECOVER` | 1 | supervisor recovers a failed fast-forward (`scripts/pull_recover.py`); 0 = batch 10 |
| `ETHER_AUTOPILOT` | 1 | swarm phase A (record) -> B (1) after `ETHER_AUTOPILOT_HEALTHY_H` (6) healthy hours |
| `ETHER_AUTOPILOT_HEALTHY_H` | 6 | healthy hours before promotion |
| `ETHER_AUTOPILOT_JUDGE_GPU_H` | 6 | GPU-hours in phase B before the kill-switch comparison |
| `ETHER_AUTOPILOT_DROP` | 0.10 | kill switch: real kept / GPU-hour down more than 10 % -> back to record |
| `ETHER_AUTOPILOT_COOLDOWN_H` | 168 | no re-promotion for this long after a rollback |
| `ETHER_GIT_NET_TIMEOUT_S` | 120 | publish fetch / push / pull timeout (a timeout is a failed step, rc 124) |
| `ETHER_PUSH_BACKOFF_S` | 120 | failed push -> next heartbeat push waits this x 2^(n-1) (kept edits ignore it) |
| `ETHER_PUSH_BACKOFF_MAX_S` | 3600 | backoff cap |

## Batch 12: stop the bleed (docs/BATCH12.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_BANDIT_REG_PENALTY` | 0 (host 1.0) | extra Beta failures per bandit pull that regressed other tests (0 = batch 11) |
| `ETHER_BANDIT_DEMOTE` | 1 | an arm whose regressed tests outnumber its pulls is not offered in that bucket (0 = off) |
| `ETHER_BANDIT_DEMOTE_MIN_N` | 20 | pulls an arm needs before it can be demoted |
| `ETHER_ROUTE_CAP_N` | 250 | a goal route (`via`: sbfl, frame, ...) with this many graded attempts and 0 kept is throttled (0 = off) |
| `ETHER_ROUTE_PROBE_EVERY` | 25 | a throttled route gets one probe attempt after this many graded attempts elsewhere |
| `ETHER_SOTA_DESCRIBE` | 1 (host 0) | 0 = never seed / requeue `describe_*` filler, even with `ETHER_SOTA_LEGACY=1` |
| `ETHER_AUTOPILOT_MIN_BASE_GPU_H` | 3 | phase-A window GPU-hours needed before a promotion |
| `ETHER_AUTOPILOT_MIN_BASE_KEPT` | 1 | phase-A window keeps needed before a promotion (baseline_kpgh > 0) |
| `ETHER_AUTOPILOT_MIN_B_KEPT` | 1 | phase-B keeps needed to confirm the swarm |
| `ETHER_AUTOPILOT_ZERO_KEEP_GPU_H` | 3 | phase B with 0 keeps after this many GPU-hours rolls back (judged or not) |
| `ETHER_EXEMPLAR_SHOW` | 0 (host 1) | every fix_test prompt gets up to `ETHER_EXEMPLAR_K` gate-kept diffs (never the goal's own) |
| `ETHER_EXEMPLAR_K` | 2 | exemplars shown per prompt (1-2), inside the prompt's char budget |
| `ETHER_PASS_BUDGET_S` | 0.8 x `ETHER_TICK_TIMEOUT_S` (1440) | a writer pass starts no attempt it cannot finish inside this |
| `ETHER_PASS_RESERVE_S` | 180 | seconds kept free at the end of a pass (learning summary, publish) |
| `ETHER_TIMING_TIMEOUT_STEP` | 0 = off (host 1.1) | a timed-out run raises secs_per_file by at most this factor (was up to 2.5x) |
| `ETHER_GATE_TIMEOUT_MAX_S` | 900 (host 600) | gate / baseline timeout cap |
| `ETHER_QUARANTINE_K` | 3 | baseline timeouts / empty baselines (summed over goals) that quarantine a test file |
| `ETHER_QUARANTINE_GOALS` | 2 | distinct goals that must have aborted on the file (one goal alone uses `ETHER_ABORT_MAX`) |
| `ETHER_QUARANTINE_S` | 259200 | how long a quarantined test file blocks the goals it guards after its last abort |
| `ETHER_ABORT_MAX` | 6 (host 3) | batch 10 per-goal park after this many baseline aborts; host default lowered by batch 12 |

## Batch 12b: temperature, swarm gate, route caps (docs/BATCH12B.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_TEMP_POLICY` | 0 (host 1) | fix_test / lint run at T=0.0 unless a bounded exploration draw lets the `ETHER_SAMPLE_TEMP` schedule through; swarm candidate 0 is always T=0.0 |
| `ETHER_TEMP_PROBE_N` | 30 | graded hot (T>0) attempts of probing before the keeps decide |
| `ETHER_TEMP_PROBE_SHARE` | 0.10 | hot share while probing |
| `ETHER_TEMP_MIN_KEPT` | 1 | hot keeps needed after the probe to keep a hot share |
| `ETHER_TEMP_PARITY` | 0.8 | hot kept/attempt must be >= this x the T=0 rate |
| `ETHER_TEMP_HOT_SHARE` | 0.30 | hot share once hot has earned it |
| `ETHER_TEMP_REPROBE_EVERY` | 100 | with a dead hot lane, one hot attempt per this many graded attempts |
| `ETHER_SWARM_GATE` | 0 (host 1) | a swarm critic rejection skips the test gate for that reply once the critic has no false rejections |
| `ETHER_SWARM_GATE_MIN` | 30 | gated rejected replies needed before the gate may skip |
| `ETHER_SWARM_GATE_MAX_KEPT` | 0 | kept edits among them the critic may have rejected |
| `ETHER_SWARM_GATE_AUDIT` | 0.10 | share of rejected replies gated anyway; one kept audit turns the gate off |
| `ETHER_ROUTE_CAP_MAP` | (host `frame=40,test_import_assign=7`) | per-route N for the batch 12 zero-yield route throttle |

## Batch 12c: keep guard (docs/BATCH12C.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_KEEP_STRUCT` | 0 (host 1) | before the gate: reject a big deletion, a removed public def / class / method, a function turned into a constant return / pass / `...`, a gutted function, a dropped attribute update, a new undefined name |
| `ETHER_KEEP_MAX_DELETE` | 0.30 | largest share of a file's lines an edit may delete (net) |
| `ETHER_KEEP_MIN_LINES` | 20 | files shorter than this skip the deletion check |
| `ETHER_KEEP_STUB_MIN_STMTS` | 3 | a function with at least this many statements may not become a stub |
| `ETHER_KEEP_MAX_FN_SHRINK` | 0.60 | largest share of a function's lines an edit may remove |
| `ETHER_KEEP_FN_MIN_LINES` | 25 | functions shorter than this skip the shrink check |
| `ETHER_KEEP_F821` | 1 | 0 = skip the ruff "new undefined name" check |
| `ETHER_RUFF` | (PATH) | ruff executable for the F821 check; none found = check skipped |
| `ETHER_KEEP_GUARD` | 0 (host 1) | after the gate passes: dependents + smoke run at the parent and with the edit in a clean env (no ETHER_*); any new failing / vanished test id, a timeout or missing results rejects |
| `ETHER_KEEP_SMOKE` | ladder, goal_source, registry, evolve tests | comma list of the fixed smoke files |
| `ETHER_KEEP_DEPS_MAX` | 60 | more dependent test files than this = reject (cannot verify inside the pass) |
| `ETHER_KEEP_AUDIT` | 0 (host 1) | ledger every keep; next pass re-runs the last K keeps' dependents and reverts (new commit) a keep its own edit broke |
| `ETHER_KEEP_AUDIT_K` | 3 | unaudited keeps re-run per pass (each once), inside the pass budget |

## Batch 13: self-sync (docs/BATCH13.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_ATTEMPT_WORKTREE` | 0 (host 1) | real-goal attempts edit and gate a scratch git worktree; a keep becomes one `ether keep: <goal>` commit in the live checkout |
| `ETHER_ATTEMPT_DIR` | `<tmp>/ether_attempt` | where the scratch worktree lives (one per live root; stale ones are removed at pass start) |
| `ETHER_PULL_RECONCILE` | 0 (host 1) | supervisor pull = abort half operations, archive + restore host files, quarantine human edits in a named stash, merge origin/main (artifact conflicts theirs), push local-only commits, canary. Never a reset |
| `ETHER_PULL_PUSH` | 1 | 0 = reconcile does not push local-only commits |
| `ETHER_CANARY` | 1 | 0 = no canary after a reconciled pull that changed code |
| `ETHER_CANARY_TESTS` | batch 11 / 12 / 12b / 12c / 13 + host_supervisor tests | comma list of globs the canary runs (clean env, gate sandbox) |
| `ETHER_CANARY_TIMEOUT_S` | 900 | one canary test-set run |

## Batch 14: learning yield (docs/BATCH14.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_BANDIT_ROUTE_SUSPEND` | 0 (host 1) | per-route arm suspension; replaces the batch 12 bucket-wide demotion |
| `ETHER_BANDIT_ROUTE_MIN_N` | 20 | pulls of an arm on a route before it can be suspended there |
| `ETHER_BANDIT_ROUTE_REG_RATE` | 1.0 | suspend above this many broken tests per pull (unless the arm keeps better than its route) |
| `ETHER_BANDIT_ROUTE_PROBE` | 30 | a suspended arm is offered again once per this many pulls on the route |
| `ETHER_ROUTE_COOL_N` | 0 (host 60) | a route whose last N graded attempts kept nothing is throttled (probe rule of `ETHER_ROUTE_PROBE_EVERY`); when every known route is throttled, the least recent one runs |
| `ETHER_SOTA_FILLER_SHARE` | 1.0 (host 0.2) | most of the SOTA score (`sota.json` `score`) that filler + legacy-ladder goals may make up; reverted stub keeps count 0 when capped; describe seeding stops at the cap |

## Batch 15: stale spans (docs/BATCH15.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_SPAN_REBASE` | 1 | re-anchor a span goal on the attempt tree before each prompt (fresh / relocated / whole_function / rewindowed); apply relocates the shown text on a unique match only; one re-prompt on a stale span |

## Batch 16: gate yield, baseline cache, publish guard (docs/BATCH16.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_GATE_STAGED` | 1 | before the full after-run: target node(s) alone, then the guard core (test file + direct importers); either can only REJECT early; acceptance is still the full suite in one run |
| `ETHER_BASELINE_CACHE` | 1 | reuse a complete guard-suite baseline for the same code tree + exact suite (+ interpreter, jail, sandbox flags); stored in .git/ether_baseline_cache.json |
| `ETHER_BASELINE_CACHE_TTL_S` | 21600 | max age of a cached baseline |
| `ETHER_REGRESSION_RETRY` | 1 | one extra try after a regression, told the broken tests' names and traceback ends |
| `ETHER_FEEDBACK_CHARS` | 900 | chars of last-try feedback in the prompt (was 400) |
| `ETHER_GATE_TIMEOUT_PER_FILE` | 1 | gate timeout from per-file junit times + process overhead when the suite's files were measured |
| `ETHER_PUBLISH_JOURNAL_ONLY` | 1 | publish a code path only when its live content matches the keep journal (a gated keep wrote it) |

## Batch 17: lazy baseline, code-only cache key, gate telemetry (docs/BATCH17.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_LAZY_BASELINE` | 1 | fix_test goals on the staged gate: model call and target stage first; the pre-edit guard-suite baseline runs only when the target passes (exact original bytes restored for the run); 0 = baseline before every model call (batch 16) |
| `ETHER_BASELINE_CODE_KEY` | 1 | baseline cache key hashes HEAD's code listing without artifacts/ and memory/, so host telemetry commits do not invalidate it; 0 = HEAD's whole tree id (batch 16) |

## Batch 18: route shares, reply repair, resolved-goal prune (docs/BATCH18.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_ROUTE_SHARE` | 0 (host 1) | budgeted route shares replace the batch 12/14 route cap + cool-off: a route is throttled only while its share of the last window is above its target; 0 = old rule |
| `ETHER_ROUTE_HALF_LIFE` | 300 | graded attempts after which an attempt's weight in the route keep rate halves |
| `ETHER_ROUTE_PRIOR_N` | 40 | prior strength (attempts) of the route keep-rate posterior |
| `ETHER_ROUTE_PRIOR_MULT` | 1.5 | prior mean = pooled keep rate x this (optimism for routes with few attempts) |
| `ETHER_ROUTE_MIN_SHARE` | 0.05 | minimum budget share of every route that has runnable goals (at most half the budget in total) |
| `ETHER_ROUTE_SHARE_WINDOW` | 40 | graded attempts the recent share is measured over |
| `ETHER_REPLY_REPAIR` | 1 | deterministic repairs of unparseable replies (close brackets / strings, drop a cut-off tail, span re-alignment, function to end of reply); repaired edits still pass every pre-gate and the unchanged gate |
| `ETHER_REPLY_RETRY` | 1 | one extra try with a bigger reply cap after a cut-off or unparseable reply that no repair fixed (one model call at a time) |
| `ETHER_REPLY_RETRY_MULT` | 1.5 | reply cap multiplier for that retry |
| `ETHER_REPLY_RETRY_MAX` | 1152 | reply cap ceiling for that retry |
| `ETHER_PRUNE_RESOLVED` | 1 | drop open goals whose target node passes (one pytest run of all open node ids) or whose lint finding is gone, without a model call |
| `ETHER_PRUNE_EVERY_S` | 1800 | seconds between prune runs |

## Batch 19: lazy baseline everywhere, change-gated prune, goal supply, shorter nap (docs/BATCH19.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_LAZY_BASELINE_ALL` | 0 (host 1) | lazy baseline also for goals with a baseline abort on record, whole-suite guards and lint goals (lint target stage = the lint check); the baseline keeps its abort backoff when it runs |
| `ETHER_PRUNE_CHANGED_ONLY` | 1 | the resolved-goal prune re-checks a goal only once per code tree (gate_stages.tree_key); 0 = batch 18 (every open node every run) |
| `ETHER_PRUNE_MAX_NODES` | 16 | at most this many test nodes per prune run (goals whose own file / test file changed first) |
| `ETHER_GOAL_SUPPLY` | 0 (host 1) | self-growing goal supply (core/agent/goal_supply.py): variant targets for exhausted goals + extra real-bug ruff rules; real findings only |
| `ETHER_SUPPLY_MAX_NEW` | 6 | new goals per supply run |
| `ETHER_SUPPLY_EVERY_S` | 1800 | seconds between supply runs |
| `ETHER_SUPPLY_LINT_RULES` | F823,F632,F601,F602,F631,F702,F704,F706,B006,PLE | ruff rules of the lint_ext source (empty = source off) |
| `ETHER_WORK_NAP_S` | unset (host 10) | supervisor nap after a pass that had work (unset = the 60 s idle poll) |

## Batch 20: experience memory v2 + A/B, reply format lock, lint reply fit, route floor (docs/BATCH20.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_MEMORY_V2` | 0 (host 1) | experience memory v2 (core/agent/experience.py): up to K gate-kept edits ranked by token overlap + route + file + error kind, plus "avoid" rules from this goal's earlier failures, in one compact block; replaces the v1 exemplar show |
| `ETHER_MEMORY_AB` | 1 | deterministic per-attempt A/B (sha1 of goal id + prior tries): "mem" gets the block, "ctl" gets no memory; arm in every row (mem_ab) and learning_summary memory_ab; 0 = always "mem" |
| `ETHER_MEMORY_K` | 2 | kept edits per block (max 3) |
| `ETHER_MEMORY_CHARS` | 900 | block size cap in characters (about 270 tokens), never more than the room the code context leaves |
| `ETHER_MEMORY_AVOID` | 3 | avoid rules per block (max 5; 0 = none) |
| `ETHER_REPLY_FORMAT` | off (host contract) | reply format lock (core/agent/reply_format.py): contract = stricter prompt contract + Ollama stop sequences at prose after the code; json = Ollama structured output {"code": ...}, parsed back with fallback to the raw reply |
| `ETHER_LINT_REPLY_FIT` | 1 | lint goals get a reply cap that fits their function (was 240 tokens for every lint goal); a function too large for any reply becomes an edit window on the finding's line |
| `ETHER_ROUTE_MIN_RUNNABLE` | 0 (host 4) | route floor: while fewer goals than this are selectable, release the throttled route closest to its share budget (learning_summary real_queue.released_routes) |

## Batch 21: test growth, type goals, impact selection, core-stage reuse (docs/BATCH21.md)

| Flag | Default | Effect |
|------|---------|--------|
| `ETHER_TEST_GROWTH` | 0 (host 1) | test-growth goals (core/agent/test_growth.py): the model writes a new test for an under-tested function; kept only if static non-trivial, new file in tests/grown, passes 3 times, fails on >= ETHER_GROW_MIN_KILL of the target's mutants, 0 regressions |
| `ETHER_GROW_RUNS` | 3 | stable runs on unchanged code |
| `ETHER_GROW_MUTANTS` | 6 | mutants per check (spread over the function) |
| `ETHER_GROW_MIN_KILL` | 0.5 | share of mutants the new test must fail on (at least 1) |
| `ETHER_GROW_MAX_OPEN` | 3 | open grow goals at most |
| `ETHER_GROW_MAX_NEW` | 2 | new grow goals per supply run |
| `ETHER_GROW_ALL_MUTANTS` | 0 | run every mutant (measurement); 0 = stop once decided |
| `ETHER_GROW_REPLY` | 700 | reply tokens for a grown test |
| `ETHER_TYPE_GOALS` | 0 (host 1) | mypy findings as lint goals (core/agent/type_goals.py), real codes only; the target check re-runs mypy on the file; silencers are not a fix |
| `ETHER_TYPE_CODES` | name-defined,attr-defined,call-arg,call-overload,index,operator,return-value,used-before-def | mypy codes that become goals |
| `ETHER_MYPY_CACHE` | <tmp>/ether_mypy_cache | mypy cache dir |
| `ETHER_IMPACT` | off (host on) | impact selection for the guard suite (core/agent/impact.py): on = the impact-complete set when it fits ETHER_IMPACT_MAX_FILES, else the capped guard with unreachable files replaced by the closest impact tests; shadow = log only; uncertain = old guard |
| `ETHER_IMPACT_MAX_FILES` | 24 | largest impact-complete set run as the suite |
| `ETHER_IMPACT_FILL` | 1 | capped mode: replace unreachable guard files with impact tests (0 = drop them, faster) |
| `ETHER_GATE_REUSE` | 0 (host 1) | the full stage does not re-run the files the core stage ran on the same edited tree; results merged |

## Batch 22 (docs/BATCH22.md)

| flag | default | effect |
|---|---|---|
| `ETHER_PASS_TREEKILL` | 0 (host 1) | supervisor: the pass child writes to temp files (no pipes); a timed-out pass is killed with its whole tree (taskkill /T /F, windowless) |
| `ETHER_SUP_WATCHDOG` | 0 (host 1) | supervisor watchdog thread: no loop progress for ETHER_SUP_STALL_S -> kill the pass tree, state "watchdog_exit", release the lock, exit 75 (the task restarts it); records down gaps (reboot yes/no) in supervisor.json "gaps" |
| `ETHER_SUP_STALL_S` | 3600 | watchdog limit (a pass is cut at ETHER_TICK_TIMEOUT_S 1800; pull + canary stay well under) |
| `ETHER_SUP_TAKEOVER` | 0 (host 1) | a new supervisor that finds the lock held while supervisor.json is older than ETHER_SUP_STALE_S kills the stale holder's tree and takes the lock (supervisor.json "takeover") |
| `ETHER_SUP_STALE_S` | 5400 | heartbeat age that counts as a stale holder |
| `ETHER_ROUTE_RETIRE` | 0 (host 1) | a route with >= ETHER_ROUTE_RETIRE_N graded attempts and 0 keeps is retired: goals blocked "route_retired", no new sbfl goals, no route_share floor |
| `ETHER_ROUTE_RETIRE_N` | 300 | attempts before a 0-keep route retires |
| `ETHER_ROUTE_RETIRE_PROBE` | 200 | one probe attempt after this many graded attempts on other routes (0 = never); a keep lifts the retirement |
| `ETHER_ROUTE_TYPE_SPLIT` | 0 (host 1) | mypy goals (via type_check) are their own route in route_share instead of sharing "lint" |
| `ETHER_BASELINE_FILE_CACHE` | 0 (host 1) | per-test-file baseline cache keyed on the file's import closure + conftests + pytest config + config/ + gate flags; only all-pass files are served; uncertain (dynamic) files always run |
| `ETHER_MEMORY_AB_ADAPT` | 0 (host 1) | memory A/B split follows P(mem better): >= 0.95 -> 80/20 mem, <= 0.05 -> 20/80, else 50/50 (needs ETHER_MEMORY_AB_MIN_N per arm) |
| `ETHER_MEMORY_AB_MIN_N` | 60 | graded attempts per arm before the split may move |
| `ETHER_LEARN_STATS` | 0 (host 1) | learning_summary "learn_stats": P(mem better), mem share, 7-day filler rates, per-route retire report |

## Batch 23 (docs/BATCH23.md)

| flag | default | effect |
|---|---|---|
| `ETHER_QUEUE_FLOOR` | 0 (host 1) | retired-route goals count as route_retired before exhausted, readmit skips them, refill.ensure readmits due goals every pass and runs a starvation supply when selectable < ETHER_QUEUE_FLOOR_N; why_blocked reports exhausted_detail (due / cooling / final) and next_retry only in the future |
| `ETHER_QUEUE_FLOOR_N` | 4 | selectable goals below which the starvation supply runs |
| `ETHER_SUPPLY_STARVE_EVERY_S` | 600 | at most one starvation supply run per this many seconds |
| `ETHER_SUPPLY_STARVE_MAX_NEW` | 12 | goals one starvation supply run may add (normal runs: ETHER_SUPPLY_MAX_NEW) |
| `ETHER_SCAN_FAST` | 0 (host 1) | failing-test scan shards run without the SBFL tracer while the sbfl route is retired |
| `ETHER_SCOUT_BACKOFF` | 0 (host 1) | each scouts shard that adds nothing doubles the scouts cooldown (ETHER_SCOUT_EVERY_S x 2^dry); a shard that adds a goal resets it |
| `ETHER_SCOUT_BACKOFF_MAX_S` | 14400 | longest scouts cooldown under backoff |
| `ETHER_TYPE_CODES_EXT` | 0 (host 1) | mypy goals also for union-attr, arg-type, assignment, dict-item, list-item, no-redef (core codes offered first); the target check always looks for the goal's own code |
| `ETHER_TEMP_REPROBE_DECAY` | 0 (host 1) | each hot attempt since the last hot keep doubles the T>0 re-probe interval (ETHER_TEMP_REPROBE_EVERY x 2^k) |
| `ETHER_TEMP_REPROBE_MAX_DOUBLINGS` | 4 | most doublings (100 -> 1600 graded attempts) |
| `ETHER_TEMP_HOT_MAX` | 0 = no cap (host 0.3) | highest temperature a policy-allowed hot call or swarm candidate runs at |
| `ETHER_BASELINE_SHARD` | 0 (host 1) | with the file cache: uncached baseline files run in shards of about ETHER_BASELINE_SHARD_S measured seconds; each finished shard's all-pass files are cached at once; any unfinished shard is still a baseline abort |
| `ETHER_BASELINE_SHARD_S` | 180 | target measured seconds per baseline shard (a slower file runs alone) |
| `ETHER_JOBS_PRUNE` | 0 (host 1) | host_main moves pending heartbeat jobs (answered while the host is alive) and superseded publish jobs to artifacts/jobs/done with a report; nothing is run or deleted; LIVE jobs untouched |
| `ETHER_JOBS_PRUNE_HEARTBEAT` | medic_hb | heartbeat job families |
| `ETHER_JOBS_PRUNE_SUPERSEDE` | gem_energy_publish | families where only the newest pending job stays |
| `ETHER_JOBS_PRUNE_MAX` | 200 | most jobs moved per pass |

## Batch 24 (docs/BATCH24.md)

| flag | default | effect |
|---|---|---|
| `ETHER_ROUTE_LEDGER` | 0 (host 1) | durable lifetime route ledger (memory/learning/route_ledger.json): cumulative per-route counts and retired_ever state survive MAX_TRAJ=2000 trajectory rotation; only a real probe keep lifts retirement |
| `ETHER_DEDUP_RETRY` | 0 (host 1) | break T=0.0 duplicate_reply / no_change loops: rotate bandit.choose to untried arms on retries, seed prior failure feedback on tries >= 2, and early-cool goals stuck in consecutive duplicate/no_change outcomes |
| `ETHER_DEDUP_STUCK_N` | 2 | consecutive duplicate_reply / no_change fails before a goal is cooled early to MAX_TRIES |
| `ETHER_GROW_CONTEXT` | 0 (host 1) | test_growth prompt includes referenced top-level constants and helpers from the target module (capped to ETHER_GROW_CONTEXT_CHARS) and skips candidates calling side-effect helpers |
| `ETHER_GROW_CONTEXT_CHARS` | 1200 | max characters of referenced module definitions appended to a test_growth prompt |
| `ETHER_GROW_RETRY` | 0 (host 1) | test_growth gets one repair retry when the first generated test fails at the static or stable stage, feeding back the exact pytest failure tail (honest gate unchanged) |
| `ETHER_SUPPLY_LINT_V2` | 0 (host 1) | append high-yield static-bug ruff rules (B007, B018, B023, B904, B905, F541) to goal_supply lint_ext |

## Batch 25 (docs/BATCH25.md)

| flag | default | effect |
|---|---|---|
| `ETHER_AGENTIC_CONTEXT` | 0 (host 1) | inject compact signatures/fields of local repo symbols imported and referenced by the target function or error into build_prompt (core/agent/agentic_ctx.py) |
| `ETHER_AGENTIC_CONTEXT_CHARS` | 900 | max characters of cross-file local symbol signatures added to a prompt |
| `ETHER_PREGATE_REPAIR` | 0 (host 1) | for lint/type_check goals, run single-file mypy/ruff after apply_edit before pytest; if still failing, revert and give 1 bounded self-repair call with the exact diagnostic (honest gate unchanged) |
| `ETHER_SPEC_DRIFT_TRIAGE` | 0 (host 1) | drop/block 0-source-frame test-body AssertionError failures as spec_drift instead of burning test_import GPU attempts on stale spec assertions (core/agent/spec_drift.py) |
| `ETHER_CPU_GPU_OVERLAP` | 0 (host 1) | single daemon thread pre-warms next goal lookup, AST signature cache, and file hashes (strictly read-only) while Ollama runs on the GPU (core/agent/prefetch.py) |

## Batch 26 (docs/BATCH26.md)

| flag | default | effect |
|---|---|---|
| `ETHER_BASELINE_DYNAMIC_CACHE` | 0 (host 1) | safely cache uncertain/script-run/glob test files with no live network or live-artifact dependencies by fingerprinting all referenced repo subtrees (core/, scripts/, docs/, config/, gems/) into the per-file baseline cache key |
| `ETHER_CROSS_FILE_TYPE_FIX` | 0 (host 1) | allow type_check goals with a local non-protected callee in another repo file to emit an optional atomic 2-file edit (# FILE: <rel>) verified by mypy on both files + full unchanged regression gate (core/agent/cross_file_type.py) |
| `ETHER_MEMORY_SHARPEN` | 0 (host 1) | prioritize exact mypy/ruff error-code-matched kept diffs (+0.25 bonus) in experience.score() and deduplicate redundant repeat/no-change avoid-rules |
| `ETHER_LEARN_STATS_V2` | 0 (host 1) | add compact 7-day telemetry (dup_share_7d, pregate_repair_7d, test_growth_7d, spec_drift_blocked) to learning_summary learn_stats |

## Batch 27 (docs/BATCH27.md)

| flag | default | effect |
|---|---|---|
| `ETHER_OLLAMA_HEAL` | 0 (host 1) | on recoverable Ollama 5xx/OOM in live_edit_tx._ask, retry once with halved num_ctx + trimmed prompt and (if still failing) once after a rate-limited hidden Ollama restart (core/agent/ollama_heal.py) |
| `ETHER_OLLAMA_RESTART_COOLDOWN_S` | 300 | minimum seconds between automatic hidden Ollama restarts |
| `ETHER_INFRA_BACKOFF` | 0 (host 1) | track consecutive infra errors per goal in memory/learning/infra_backoff.json; cool poison goals as infra_cooling and rotate once inside sota.run() (core/agent/infra_backoff.py) |
| `ETHER_INFRA_BACKOFF_N` | 2 | consecutive infra errors on one goal before exponential cooldown starts |
| `ETHER_INFRA_BACKOFF_S` | 3600 | base cooldown seconds for a cooled poison goal (doubles up to 6 h cap) |
| `ETHER_SELFCHECK_LIGHT` | 0 (host 1) | run scripts/host_selfcheck in a short-lived hidden subprocess so imported module RAM is reclaimed immediately, falling back to AST+compile verification on MemoryError |
| `ETHER_ROUTE_LEDGER_SEED` | 0 (host 1) | monotonically seed zero-keep lifetime route counts from bandit_<kind>.json into route_ledger so aged-out dead routes (e.g. sbfl 0/659) stay retired |
| `ETHER_DUP_TEMP_ESCAPE` | 0 (host 1) | bump only a retry that already hit a duplicate-reply miss at T=0.0 to ETHER_DUP_ESCAPE_TEMP (capped by ETHER_TEMP_HOT_MAX) |
| `ETHER_DUP_ESCAPE_TEMP` | 0.25 | sampling temperature used for a single duplicate-reply escape retry |

## Batch 28 (docs/BATCH28.md)

| flag | default | effect |
|---|---|---|
| `ETHER_STRUCT_GATE_V2` | 0 (host 1) | AST structural keep guards in core/agent/keep_guard.py rejecting signature drift (adding self/cls to module-level functions or changing required arg counts), dummy parameter-name string-literal call stand-ins (e.g. `_budget_ok("self", "budget", "cost")`), and 1-statement stubbing of stateful/logic functions even under 25 lines |
| `ETHER_SUPPLY_AUTOGROW` | 0 (host 1) | bypass scout dry exponential backoff when selectable == 0 (rate-limited by ETHER_SCOUT_STARVE_COOLDOWN_S) and expand goal_supply lint discovery with LINT_EXT_RULES_V3 crisp single-function zero-import Ruff rules |
| `ETHER_SCOUT_STARVE_COOLDOWN_S` | 300 | minimum seconds between scout runs during complete starvation (selectable == 0) when ETHER_SUPPLY_AUTOGROW=1 |
| `ETHER_QUEUE_EPOCH_REFRESH` | 0 (host 1) | when selectable < floor, selectively reopen up to ETHER_EPOCH_REFRESH_MAX exhausted lint/type_check goals that were exhausted under an older capability epoch (once per epoch, skipping retired routes) |
| `ETHER_CAPABILITY_EPOCH` | 28 (host 31) | monotonic capability epoch stamped when goals exhaust; bumping it lets ETHER_QUEUE_EPOCH_REFRESH reopen older exhausted goals once |
| `ETHER_EPOCH_REFRESH_MAX` | 12 | maximum exhausted lint/type_check goals reopened per capability-epoch refresh pass |
| `ETHER_GROW_MUTANT_FIX` | 0 (host 1) | require >=2 compiled mutants per test_growth candidate, allocate fair per-symbol referenced_context budgets so multi-constant functions do not truncate later symbols, prioritize self-contained targets, and record target_mutants early |
| `ETHER_DUP_AVOID_DIFF` | 0 (host 1) | record compact failed-edit diffs on local trajectories/session retries and inject a strictly budgeted PREVIOUS FAILED ATTEMPTS (DO NOT REPEAT) block into retry prompts (core/agent/sampling.py & sota.py) |
| `ETHER_DUP_AVOID_CHARS` | 350 | maximum characters for the PREVIOUS FAILED ATTEMPTS (DO NOT REPEAT) retry block |

## Batch 29 (docs/BATCH29.md)

| flag | default | effect |
|---|---|---|
| `ETHER_MEMORY_STRICT_MATCH` | 0 (host 1) | enforce minimum relevance threshold (`ETHER_MEMORY_MIN_SCORE`) and require route/error-code alignment in `experience.retrieve()` so unrelated cross-route or mismatched-rule exemplars do not dilute 4B prompts |
| `ETHER_MEMORY_MIN_SCORE` | 0.35 | minimum similarity+bonus score required for an exemplar to be shown when `ETHER_MEMORY_STRICT_MATCH=1` |
| `ETHER_TYPE_AST_CONTEXT` | 0 (host 1) | extract compact AST type context (local annotations, callee signatures/returns, and class/TypedDict fields) for `type_check` goals in `core/agent/agentic_ctx.py` |
| `ETHER_TYPE_AST_CHARS` | 450 | maximum characters for the AST-guided `Type context:` block injected into `type_check` prompts |
| `ETHER_GROW_ORACLE_PROBE` | 0 (host 1) | run a safe, read-only, isolated 1-shot windowless subprocess probe on pure `test_growth` candidates and inject verified runtime examples into `test_growth.prompt()` |
| `ETHER_GROW_ORACLE_CHARS` | 320 | maximum characters for the `Observed runtime examples` block injected into `test_growth` prompts |
| `ETHER_LOCALIZE_ERROR_SPAN` | 0 (host 1) | mark the exact offending line in `lint` and `type_check` prompt snippets with a prompt-only `# <-- TARGET ERROR: <code>` marker and add a 1-line surgical edit instruction |

## Batch 30 (docs/BATCH30.md)

| flag | default | effect |
|---|---|---|
| `ETHER_TYPING_IMPORT_AUTO` | 0 (host 1) | AST-safe automatic `from typing import ...` injection/extension for allowlisted standard typing symbols (`Optional`, `Mapping`, `Union`, etc.) before `keep_guard.structural` and the gate run (`core/agent/typing_imports.py`, `core/agent/sota.py`) |
| `ETHER_GROW_ORACLE_V2` | 0 (host 1) | branch-covering AST + referenced module-constant mining, numeric comparison boundaries, composite delimiter keys, multi-arg pairing, and distinct-output prioritization in `test_growth.probe_oracle()` |
| `ETHER_FLAG_ATTRIBUTION` | 0 (host 1) | stamp compact `caps` (capability epoch, active SOTA flags, rule family) on each trajectory and publish `attribution` (`by_epoch`, `by_rule_family`, `by_flag`) in `artifacts/learning_summary.json` (`core/agent/attribution.py`, `core/agent/outcome.py`) |
| `ETHER_JOBS_PRUNE_MEDIC` | 0 (host 1) | auto-archive `medic_hb_*.json` pending jobs when host is alive, fresh `app_alive.json` exists, or age >= `ETHER_JOBS_PRUNE_MEDIC_AGE_S` (300s), while keeping at most 1 newest `gem_energy_publish_*.json` (`core/agent/jobs_prune.py`) |
| `ETHER_JOBS_PRUNE_MEDIC_AGE_S` | 300 | maximum age in seconds before a pending `medic_hb_*.json` job is auto-archived to `artifacts/jobs/done/` when `ETHER_JOBS_PRUNE_MEDIC=1` |


## Batch 31 (docs/BATCH31.md)

| flag | default | effect |
|---|---|---|
| `ETHER_REPAIR_LEDGER` | 0 (host 1) | block lint/type cleanup goals on functions restored after a harmful keep (`config/repair_ledger.json`), drop those edits from the exemplar memory, and re-audit the last `ETHER_REPAIR_REAUDIT_K` retained keeps every pass with the refactor guard (`core/agent/repair_ledger.py`) |
| `ETHER_REPAIR_REAUDIT_K` | 12 | retained `ether keep:` commits re-checked per pass (each commit once; new harmful keeps go to `memory/learning/repair_ledger_live.json`) |
| `ETHER_GROW_SUPPLY_V2` | 0 (host 1) | test_growth supply counts only grow goals that can still run and skips already-known ids (exhausted grow goals no longer hold every slot) |
| `ETHER_GROW_ORACLE_PROVENANCE` | 0 (host 1) | follow parameters through `partition`/`split` into the module dicts they index and probe composite keys in the right order (e.g. `hinted_arms`) |
| `ETHER_GROW_ORACLE_SYNTH` | 0 (host 1) | when the model's test fails, write a characterization test from verified probe observations and run it through the same test_growth gate; keeps tagged `grow_source=oracle_synth` |
| `ETHER_LINT_HINTS` | 0 (host 1) | one-line rule-specific transformation hint plus "change nothing else" for lint and mypy goals (`core/agent/lint_hints.py`) |
| `ETHER_DEDUP_ESCALATE` | 0 (host 1) | after a dedup skip: one extra try, a temperature above every temperature that duplicated, and a T=0.0 prompt that already failed starts at the escape temperature (`core/agent/sampling.py`, `core/agent/sota.py`) |
| `ETHER_DUP_ESCALATE_STEP` | 0.1 | temperature step above the hottest duplicated try |
| `ETHER_DUP_ESCALATE_MAX` | 0.45 | cap for escalated temperatures |
| `ETHER_STRATEGY_LAB` | 0 (host 1) | closed-loop self-evolution: one allowlisted prompt/sampling knob A/B at a time on live attempts, Beta-posterior promotion, watch window and automatic rollback, harmful keeps count as failures (`core/agent/strategy_lab.py`) |
| `ETHER_LAB_MIN_N` | 40 | graded attempts per arm before a verdict (and in the post-promotion watch window) |
| `ETHER_LAB_MAX_N` | 240 | attempts after which an undecided experiment keeps arm A |
| `ETHER_LAB_P` | 0.95 | posterior probability needed to promote (or to roll back) |
| `ETHER_LAB_RERUN_S` | 1209600 | seconds before a finished experiment is run again |

## Batch 32 (docs/BATCH32.md)

| flag | default | effect |
|---|---|---|
| `ETHER_ROUTE_YIELD_BUDGET` | 0 (host 1) | yield-weighted dynamic route budget: subtracts repair-ledger harmful keeps from route yield, tightens shrinkage prior (`min(prior_n, 20)`), and caps proven low-yield routes at `ETHER_ROUTE_LOW_YIELD_CAP` when higher-yield routes have selectable work (`core/agent/route_share.py`, `core/agent/goal_source.py`) |
| `ETHER_ROUTE_LOW_YIELD_CAP` | 0.35 | maximum target route share for a proven low-yield route when `ETHER_ROUTE_YIELD_BUDGET=1` |
| `ETHER_ROUTE_LOW_YIELD_MIN_N` | 40 | minimum graded attempts before a route can be capped as low-yield |
| `ETHER_ROUTE_LOW_YIELD_RATE` | 0.03 | verified non-harmful keep rate threshold below which a high-attempt route is capped |
| `ETHER_GROW_MODEL_EXEMPLARS` | 0 (host 1) | inject a compact grounded 1-shot verified test exemplar from `tests/grown/` into `test_growth.prompt()` and run a surgical assertion-repair pass using exact pytest failure lines on `stable` failures before falling back to `oracle_synth` (`core/agent/test_growth.py`) |
| `ETHER_REPAIR_AUTO_BLOCK` | 0 (host 1) | when `repair_ledger.reaudit()` catches a newly harmful retained keep live, immediately purge matching rows from `memory/learning/exemplars.json` on disk and propagate blocking to `strategy_lab` and `route_share` without touching tracked `config/repair_ledger.json` (`core/agent/repair_ledger.py`, `core/agent/exemplars.py`) |
| `ETHER_LAB_SEQUENTIAL` | 0 (host 1) | bounded sequential early-stopping in `strategy_lab` (`B_early` / `A_futile` after `ETHER_LAB_SEQ_MIN_N` per arm at `ETHER_LAB_SEQ_P_WIN` / `ETHER_LAB_SEQ_P_FUTILE`) + expanded safe experiment queue (`grow_model_exemplars`, `type_micro_hints`) (`core/agent/strategy_lab.py`) |
| `ETHER_LAB_SEQ_MIN_N` | 20 | minimum attempts per arm before sequential early-stopping can trigger |
| `ETHER_LAB_SEQ_P_WIN` | 0.985 | posterior probability threshold for early promotion (`B_early`) |
| `ETHER_LAB_SEQ_P_FUTILE` | 0.025 | posterior probability threshold for futility early stop (`A_futile`) |
| `ETHER_TYPE_MICRO_HINTS` | 0 (host 1) | AST/error-extracted mypy micro-hints for top `type_check` failure modes (`list-item`, `dict-item`, `union-attr`, `assignment`, `attr-defined`, `no-redef`) plus pre-gate sanity check rejecting newly added `# type: ignore` silencers or stubbed bodies (`core/agent/lint_hints.py`, `core/agent/goal_source.py`, `core/agent/sota.py`) |
