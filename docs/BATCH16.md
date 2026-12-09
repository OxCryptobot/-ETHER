# Batch 16: gate yield, baseline cache, publish guard

Built on origin/main 6ded5bb0c3 (batch 15). The doctrine is unchanged:

* host_main.py is the single writer under host_supervisor.
* The honest gate is a tool edit, the target test passing, and 0 regressions. Reward is 0/1.
* GTX 1650 + qwen3.5:4b, one model call at a time.
* Every child process stays windowless (core/winhide.py).

## Problem (committed learning_summary.json history: 954 graded real attempts, 11 kept, 82.2 h)

| outcome | rows | median secs |
|---|---|---|
| regression | 268 | 359 |
| gate aborted: baseline timeout | 162 graded (185 incl. ungraded) | - |
| tests failed | 153 | 402 |
| no function (model call + baseline, no after-run) | 80 | 206 |

Every attempt ran the full guard-suite baseline before the model call, even when the same goal had just run on the
same code. Every candidate edit then ran the full guard suite again, even when its own target test failed in the
first second. The retry prompt said only "regressed: a, b, c", cut to 400 chars.

## Changes

### 1. Staged gate: core/agent/gate_stages.py prestage(), called from goal_source.gate(); ETHER_GATE_STAGED=1

1. **target**: the target node and its open siblings run alone. A failure rejects at once ("tests failed").
2. **core**: the target's test file plus the tests that import the edited file directly (the batch 8 guard core).
   This stage runs only when the core is a strict subset of the suite. A test that passed in the baseline and fails
   here rejects at once ("regression"), with the names and traceback ends.
3. **full**: the same full guard suite as before, run as one pytest process. **This is still the only path to a
   keep.**

Why it is sound:

* A stage can only reject, and a rejection there would also be a rejection of the full run. The target must pass,
  and a baseline-passing test that fails is a regression.
* An accept still needs target pass + siblings pass + 0 regressions over the whole baseline in one run. The 0/1
  reward is unchanged.
* An infra failure in a stage (timeout, sandbox error, no results) never rejects; the full run decides.

There is one stricter case. A test could pass in the full process yet fail when its file runs alone (order
dependence), and the core stage would then reject. That costs a candidate; it never admits one.

**A target reject does not run the regression suite, so its regression count is unknown.** It is recorded as
regressions_unknown (in trajectories and learning_summary "recent"). The bandit gets regressions=None:

* The route cell counts the pull for keeps.
* The pull stays out of the regression rate (n_unk), so fail-fast cannot make an arm look safer to the batch 14
  route suspension.

Notes shift accordingly: an edit that failed its own target and also broke tests was "regression" before and is
"tests failed" now. Rows also carry gate_stage.

### 2. Regression feedback and one bounded retry

* regression_feedback(): "Your edit broke N test(s) that passed before", then up to 3 names, each with the last 3
  traceback lines. It is capped at 700 chars, and the prompt feedback cap is now ETHER_FEEDBACK_CHARS (900).
* ETHER_REGRESSION_RETRY=1: after a regression on the last try, one extra try with that feedback. At most one per
  attempt; never after an abort, an outside-path tamper or a keep-guard reject. It is still one model call at a time.

### 3. Baseline cache: gate_stages.baseline(); ETHER_BASELINE_CACHE=1, TTL ETHER_BASELINE_CACHE_TTL_S=21600

* **Key**: sha1 of the following. The cache is reused only on an exact match:
  * the code tree key: HEAD's tree id + git diff HEAD --binary + the content of untracked files of the attempt tree,
    with artifacts/ and memory/ (host telemetry) excluded;
  * the exact guard-suite list, in order;
  * the Python version, ETHER_GATE_JAIL, the sandbox flag and ETHER_GUARD_SUITE.
* **Stored only when complete**: no timeout, no sandbox error, results present (baseline_abort() == "").
* **Location**: .git/ether_baseline_cache.json (48 entries). It is never published and never committed.

Why it is sound: the baseline is a function of code + tests + interpreter + gate flags, and all of them are in the
key. Tests that read artifacts/ are the one input left out. Over the TTL, such a test could pass in the cached
baseline and fail now for an artifact reason; that is a false reject (stricter). Or it could flip the other way,
which needs an artifact flip plus the edit breaking that same test inside 6 h. The regression set itself is chosen
exactly as before (guard_suite + trim_suite).

### 4. Gate timeouts from measured per-file times; ETHER_GATE_TIMEOUT_PER_FILE=1

* run_pytest records the junit time of each test file, plus the process overhead, as EWMAs in
  artifacts/gate_timing.json (host-local, not published).
* When the suite's files were measured, the timeout is margin × (overhead + sum of their times), using the average
  for unknown files. It is still at least ETHER_GATE_TIMEOUT_S and at most ETHER_GATE_TIMEOUT_MAX_S.
* A suite of slow handler files therefore gets the time it measurably needs, instead of files × average. Nothing
  is raised without a measurement.
* Node-id runs (the target stage) never feed the per-file averages.

### 5. Publish guard: scripts/origin_publish.py; ETHER_PUBLISH_JOURNAL_ONLY=1

d0ce13e38e got out this way:

* existing_paths() adds every path in sota.json "files" (the last 20 touched files) and copies the LIVE file.
* The live core/loop/handlers/verify.py held a leaked, unkept edit, and it was published.

Now a code path is published only when attempt_tree.host_owned() holds, meaning its live content sha equals the keep
journal entry a gated keep wrote. Refused paths are reported in git_push.json "refused_code". Artifacts are
unaffected. The local-plan commit is also limited to the listed paths (git commit -m msg -- paths), so nothing else
that happens to be staged rides along.

## Measurement: scripts/gate_replay.py (ESTIMATES)

The recorded rows carry no stage times, so this is an estimate from committed data plus box timings. Nothing was
re-run on the 1650.

* gate after-run ≈ median(tests_failed) − median(no_function) = 402.3 − 206.3 = **196 s** (estimate). Both paid the
  model call and the baseline; only tests_failed paid the after-run.
* Box timings (tests/fixtures/batch16/gate_timing.json, 6 of the most-attempted recent failing goals):

  | ratio | median |
  |---|---|
  | target alone / full suite | 0.088 |
  | core / full suite | 0.19 |

  Full suites run 9.5-52 s on the box, and the target alone 1.2-1.7 s.

| | estimate |
|---|---|
| staged gate, tests_failed + siblings_failed rows (167) | **−8.3 h** of 82.2 h graded |
| staged gate, regression rows (268) | between +4.0 h (target + core pass, full still runs) and −13.3 h (target fails); the split is not in the data |
| baseline cache: attempts whose previous attempt on the same goal ran on the same origin code tree within 6 h and left a complete baseline | **242 of 1025 (23.6%)**, ≈ −13.2 h |
| baseline timeouts a cache hit would have skipped | 7 of 185 |
| regression retry | not measurable without the model; it costs at most one extra model call + gate per regression attempt |

On baseline timeouts, honestly: 145 of the 185 were on Nov 23 alone and 15 on Nov 24, the burst batch 10 / 12 fixed
with measured timeouts. There are 19 since Dec 1. The cache skips few of them; the per-file timeout is aimed at the
rest. Its effect cannot be measured until the host has recorded per-file times.

Together, roughly 20-35 h of the 82 h recorded would have gone to new attempts instead (estimate). Keeps rise only by
the gate pass rate of those extra attempts.

## Tests

* tests/test_batch16_gate.py has 17 tests. They cover:
  * the target and core rejects, accepting only via the full run, a stage infra failure, and the off switch;
  * feedback format and cap;
  * cache hit and miss (code, suite, untracked file, telemetry ignored), incomplete results never stored, TTL, off;
  * unknown regressions kept out of the route rate, and outcome passing None;
  * per-file timeout and timing;
  * the regression retry (exactly one) and the cases that don't retry;
  * the publish journal guard and the commit path limit;
  * the replay estimate.
* tests/test_batch9_sandbox.py: test_regression_two_imports_away_is_caught had an edit that failed its own target
  test, contrary to its docstring ("passes its own test"). The staged gate rejected it as "tests failed". The edit now
  really passes its own test and breaks test_d two imports away; the full run still reports "regression".

## Remaining gaps (ranked)

1. **The model writes edits that break things**: the 268 regressions and 153 test failures are model-quality bound.
   Next:
   * measure the regression retry's keep rate from the new gate_stage / regression_retry fields on the host;
   * add an AST diff-size cap, so a reply that rewrites the whole function for a one-line bug is rejected before
     the gate.
2. **Per-stage timing on the host**: the rows now carry gate_stage, baseline_cache and baseline_saved_s. After a day,
   re-run gate_replay against real stage times instead of the box ratio.
3. **sbfl instability**: the same failing test lands on different suspects across runs (batch 15).
4. **Syntax-broken replies (71)**: a deterministic indent/bracket repair pass before the gate.
5. **Host-written code outside keeps** (e.g. core/kernel/context_budget.py, which existing_paths always offered) is
   now refused by the publish guard unless journaled. If the host needs to publish such a file, it should go through
   a gated keep.
