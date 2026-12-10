# Batch 21: test-growth goals, type goals, impact selection + core-stage reuse, supply / prune visibility

The honest gate for fix_test / lint is unchanged. Test growth gets its own honest gate (below), stricter than "the
test passes". Numbers come from scripts/batch21_replay.py on this repo (tests/fixtures/batch21/replay.json) and
from tests/test_batch21.py. Host seconds are estimates (box timings x the host's measured secs per file).

## Live state at the start (origin 4927af8ea9, 19:08 COT 2026-12-09)
- **Pull and health:** the host runs 0559cd0842 (pulled as c9d3988430, 18:37 COT). Health ok, cycle 15,
  0 failures. Passes take 51-290 s, then a 10 s nap.
- **Gate:** n 80, kept 0. Rejects by stage: target 28, core 1, full 2. Medians: model 28.1 s, baseline 110 s,
  gate 33.1 s.
- **Replies:** 42 recorded, 11 cut off (6 of the 23 replies since batch 20). The 4 rows visible since batch 20
  all have reply_format "contract", and none was unparseable. That sample is too small to call.
- **memory_ab** (too small to read anything into):

  | arm | n | gate reached | target pass | kept |
  |---|---|---|---|---|
  | mem | 7 | 4 | 0 | 0 |
  | ctl | 12 | 10 | 1 | 0 |

- **Keeps:** still 11 of 1,034 real attempts.
- **Queue:** 76 open, 5 selectable, 66 runnable under budget, 61 throttled by route, 10 exhausted, no route
  released.
- **Variants and prune:** variant goals are live (recent rows with via "variant"). Prune runs were not visible in
  any artifact before this batch.

## 1. Test-growth goals (core/agent/test_growth.py, ETHER_TEST_GROWTH, route "test_growth")
- **Candidates.** Under-tested functions: top-level and public, 1-4 required args, 3-60 lines, they return a value
  and contain some logic, no I/O tokens, and their name appears in no test file.
- **Prompt.** The function source plus a contract: one pytest file, import and call the function, exact expected
  values, no mocks, skips or try/except. The reply budget is 700 tokens.
- **The gate**, all machine-checked:
  1. Static, non-trivial: it parses; it imports the target from its module and calls it; it has at least one
     non-constant assert. Not allowed: assert True, skip / xfail, bare or broad except, mock / patch /
     monkeypatch.setattr, subprocess / network, or writing files outside tmp_path.
  2. It is a new file under tests/grown/ only.
  3. It passes 3 times on the unchanged code.
  4. Mutation check: up to 6 AST mutants of the target (comparison, arithmetic, and/or, not, constant +1 / flip,
     return None), applied in the scratch tree one at a time and always restored. The test must fail on at least
     ETHER_GROW_MIN_KILL (0.5) of them. On a real example, a test that only checks the result type killed 1 of 6
     (the return-None mutant) and was rejected; a test with expected values killed 6 of 6.
  5. No regressions: the target's existing test files, run with and without the new file.
- **Keep.** The file is promoted as one journaled host commit. It gets its own bandit table (outcome.real_kind)
  and its own route in route shares.
- **Caps.** At most 3 open grow goals (ETHER_GROW_MAX_OPEN) and 2 new per supply run. Supply sources are mixed
  round-robin, so type goals cannot crowd them out. Once a test references a function, that function is no longer
  a candidate, which dedupes on its own.
- **Measured on this repo:**
  - 32 candidate functions; 165 mutants, 5.16 per function, none with zero mutants.
  - Candidate scan 0.24 s, mutant generation 0.39 s.
  - Gate cost on the box CPU: about 9.5 s per check (3 stable runs plus mutants until decided), 13 s with every
    mutant.

## 2. Type-checker goals (core/agent/type_goals.py, ETHER_TYPE_GOALS, route "type_check" inside lint)
- **Checker.** mypy, not pyright (pyright needs node). mypy is already in the dev extras next to ruff, so the host
  likely has it. Without mypy there are no goals and no clear (never a free pass).
- **Codes.** Only real defects: name-defined, attr-defined, call-arg, call-overload, index, operator, return-value
  and used-before-def. Never annotation hygiene (type-arg 195, union-attr 147, no-untyped-def 140, ...).
- **Not defects, filtered out:** platform-only names (the box is Linux and the host Windows, so each flags the
  other's branch) and the strict re-export rule.
- **Goals.** One goal per (code, file, function) inside a function, as a lint goal with checker "mypy". The
  unchanged lint gate applies: the target check re-runs mypy on the file, and the regression stages still need 0
  regressions. A finding silenced with "type: ignore", "cast(" or "Any" is not clear. Functions too large for one
  reply become an edit window.
- **Measured:**
  - 871 mypy lines on the repo; 23 goals after filtering (attr-defined 8, index 6, operator 5, call-overload 2,
    name-defined 1, call-arg 1).
  - Full run about 10 s cold, 0.4-1.5 s warm; one-file target check 0.2 s warm (box CPU).

## 3. Impact selection + core-stage reuse (core/agent/impact.py; ETHER_IMPACT, ETHER_GATE_REUSE)
- **Graph.** A static import graph over core / scripts / gems / tests / dashboard:
  - AST imports, relative imports and package __init__ chains;
  - string-literal import_module / __import__ calls;
  - in a library module, a non-literal dynamic import resolves to every repo module named as a string literal in
    that file;
  - tests that name a source path in a string literal.
  
  13 of 324 test files are "uncertain" (they run repo scripts or scan the code tree), and these are always
  included. Building the graph takes 0.9 s per code tree.
- **Finding:** the old guard suite (14.4 files on average) is a capped sample. On average 75 test files can
  statically see the edited module but are never run, for all 53 replayed files. The complete set averages 87.5
  files, about 28 min per full stage on the host at 19.2 s per file (estimate), so it is not runnable as a
  default.
- **Mode "on"** (host):
  - When the complete set fits ETHER_IMPACT_MAX_FILES (24), it runs, and that is a complete run (1 of 53
    replayed files).
  - Otherwise the run stays capped like before, with the same file budget, but guard files the edit cannot reach
    (the seeded random samples) are replaced by the closest impact tests: 2.33 of 14.4 files per run on average
    (16% of the guard's budget now aimed at tests that can see the edit).
  - Uncertain cases (conftest, a file outside the graph, a graph error) fall back to the old guard, unchanged.
  - The accept rule is unchanged.
- **Reuse (ETHER_GATE_REUSE):** the full stage no longer re-runs files the core stage just ran on the same edited
  tree; it merges their results. That saves 1.3 files per full-stage run, about 25 s on the host (estimate), and
  about 21 s net after the one larger complete run. The full stage is reached on about 3 of 80 graded attempts, so
  the hourly effect is small. The caveat is that order-dependent tests are judged in two runs instead of one.
- **Soundness check (box):**
  - 30 sampled core modules were broken at import. 434 test files failed collection, and 0 were outside their
    impact sets.
  - Then 6 modules were broken at once and every test file outside their union (10 files) was run: 0 failures
    from the probe (the one failure is unrelated).

## 4. Visibility (learning_summary)
- "supply": total, last_ts, the last run (candidates, added, by_source, secs), open goals by source, and variant
  attempts and keeps.
- "prune": total, last_ts, and the last run (nodes, secs, pending, n_dropped, infra).
- "test_growth": n, kept, the gate stage counts, mutants and killed.
- "impact": selection mode counts, complete runs, and reused files over the last 200 rows.
- Rows gain grow_stage, grow_mutants, grow_killed, impact_used, impact_complete and gate_reused.

## Flags
ETHER_TEST_GROWTH, ETHER_GROW_RUNS, ETHER_GROW_MUTANTS, ETHER_GROW_MIN_KILL, ETHER_GROW_MAX_OPEN, ETHER_GROW_MAX_NEW,
ETHER_GROW_ALL_MUTANTS, ETHER_GROW_REPLY, ETHER_TYPE_GOALS, ETHER_TYPE_CODES, ETHER_MYPY_CACHE, ETHER_IMPACT,
ETHER_IMPACT_MAX_FILES, ETHER_IMPACT_FILL and ETHER_GATE_REUSE are in docs/FLAGS.md. Code defaults are off; the
host turns on test growth, type goals, impact "on" and reuse.
