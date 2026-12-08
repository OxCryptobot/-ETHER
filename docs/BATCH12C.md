# Batch 12c: the gate no longer keeps edits that break passing tests or gut a module

Built on batch 12b (339f6efab8). Code: `core/agent/keep_guard.py`, wired into `core/agent/sota.py`
(`_attempt_real`, `_attempt_multi`, `run`), `core/agent/goal_source.py` (`run_pytest(clean_env=)`,
`test_env(clean=)`), `core/agent/outcome.py` (trajectory fields, `learning_summary.keep_audit`).
Tests: `tests/test_batch12c_keep_guard.py`, `tests/test_batch12c_audit.py`, fixtures in
`tests/fixtures/batch12c/` (the exact parent / kept texts of the three bad keeps).
12c does not change `core/registry.py`, `scripts/ether_evolve.py` or `core/loop/handlers/verify.py`.

## What went wrong (Dec 7-8 2026, origin main)

| Commit | File | Goal that kept it | What the edit did |
|---|---|---|---|
| a7424b5a32 | core/registry.py | fix_test_pipeline_plan_failure | `register()` writes `self._plans`; `get()`/`execute()`/`list_gems()` still read `self._gems`; `Plan` not imported |
| 9ac3bf84e4 | scripts/ether_evolve.py | fix_test_evolve_cycle_does_not_write_attach | `cycle()` replaced by `return {"ok": True, ...}` |
| d0ce13e38e | core/loop/handlers/verify.py | lint_F821_verify_VerificationHandler_run | 281 -> 87 lines: audit, critique, holdout stages deleted |

Full-suite failures in test_registry / test_loop_verify / test_evolve / test_ether_evolve went 7 -> 20.

Re-running the exact batch-11 gate code (guard_suite, trim_suite, run_pytest, gate) on the box at each
parent commit:

* **ether_evolve stub: the gate is blind by design.** All 85 tests of its guard suite pass with the stub,
  including test_evolve.py and test_ether_evolve.py: they only check `row["ok"]`. No test-based gate
  catches it, so 12c adds a structural guard.
* **registry and verify: the box rejects them** (6 and 12 regressions, still 4 with the suite trimmed
  after 3 aborts), but the 1650 kept them with "0 regressions". `regressions()` only counts a test that
  *passed in the gate's own baseline run*. On the 1650 that run differs from a plain `pytest`:
  1. `tests/conftest.py` skips its ETHER_* scrub when `ETHER_TEST_STATE_ROOT` is set, which every gate run
     sets. So all user-wide ETHER_* flags (setx) reach the gate's tests.
  2. It runs under the Windows job jail (64 processes, 4 GB).
  3. After baseline timeouts (15-17 on the 1650), `trim_suite` keeps only the test file plus the 6 smallest
     importers. core/registry.py has 11 direct importers.
  A test that fails, errors or is missing in that baseline is never a regression. The 1650 does not
  publish per-test baselines, so which of 1 and 2 hid these tests is not recorded. The fix does not
  depend on which one it was.
* Nothing audited a keep afterwards. Later goals took the broken file as their baseline.

A scan of 114 host edits since Oct 1 with the new structural guard flags these 3 plus two more stubs
that are still on main: `scripts/ether_app.py spawn_writer()` (db94d13d9a, Nov 30) and
`scripts/runner_register.py register()` (0d08f1522e, Nov 23), both now constant returns. It also flags 4
early planted-curriculum edits (Nov 4-7). That works out to 9 of 114 flagged.

## Fix 1: dependents + smoke, at the parent vs with the edit, in a clean env (`ETHER_KEEP_GUARD`)

After the gate says ok, and before anything is kept:

* `dependents(file)` covers every test file that imports the module (`from m import`, `import m`,
  `from pkg import (..., leaf)`), names it as a dotted string or a file path, or is named
  `test_*<stem>*.py`. There is no cap of 6. The goal's test file and `ETHER_KEEP_SMOKE` are added.
* The suite runs once with the parent content and once with the edit. Both runs use the sandbox and jail
  as before, but with **no ETHER_* flags** (`run_pytest(clean_env=True)`). The parent run is cached per
  file hash, so a second try does not pay for it again.
* The edit is **rejected** if any test id fails, errors or disappears with the edit but did not fail at
  the parent. It is also rejected on a timeout, on an empty run, when a dependent file has no results in
  either run, or when there are more than `ETHER_KEEP_DEPS_MAX` (60) files. Timeouts are clipped to the
  pass budget (1440 s), and a clipped run that times out is a reject.
* The trajectory row gets `keep_guard` / `keep_guard_new`, and the attempt note is
  `keep guard: N new failing: ...`.

Cost: two runs of the dependents, only for attempts the gate already passed (about 1 in 75 graded).

## Fix 2: structural guard before the gate (`ETHER_KEEP_STRUCT`)

The guard rejects an edit, without spending a gate run, when any of these holds:

* It deletes more than 30% of a file's lines (files of 20 lines or more).
* It removes a public def, class or method.
* It turns a function of 3 or more statements into `return <literal>`, `pass`, `...` or
  `raise NotImplementedError`.
* It shrinks a function of 25 lines or more by more than 60%.
* A changed method stops updating `self.X` while other methods read X and nothing else updates it.
* It adds an undefined name (ruff F821, when ruff is installed).

The guard does not apply when the goal's text asks for it (delete / remove / drop / stub / simplify /
dead code). The model gets the reason as feedback. All three real cases are rejected (see the tests).

## Fix 3: post-keep audit with auto-revert (`ETHER_KEEP_AUDIT`)

* Every keep is written to `memory/learning/kept_ledger.json`: goal, arm, bucket, files, content hashes,
  the dependents suite, and the parent failures. The parent text goes to `memory/learning/keep_blobs/`.
  Nothing from memory/ is published.
* At the start of the next pass, `sota.run` re-runs the dependents of the last `ETHER_KEEP_AUDIT_K` (3)
  unaudited keeps, each once, and only while the pass budget covers two runs plus an attempt and the
  reserve.
* When a new failure goes away with the parent content, the parent content is written back and committed
  as `keep-audit: revert <goal> (N new failing tests)`. That is a new commit, never a reset. The goal is
  reopened, the arm is credited reward 0 with regressions, and a lesson is recorded. If the file has
  changed since the keep, nothing is reverted ("changed since keep"). If the failures persist with the
  parent content, the result is "not attributable" and nothing is reverted.
* `learning_summary.json` gets `keep_audit`: totals (kept, audited, reverted, rejected_struct,
  rejected_dependents, ...), pending count, and the last 6 events. Counts only, no diffs.

## Flags

All three are off in code and on through `config/host_defaults.json` (`ETHER_KEEP_STRUCT=1`,
`ETHER_KEEP_GUARD=1`, `ETHER_KEEP_AUDIT=1`). Thresholds are in docs/FLAGS.md ("Batch 12c").

## Targets (first 48 h on the 1650)

* 0 keeps that add a full-suite failure. Check learning_summary `keep_audit.totals.reverted` (each one is
  a miss the pre-keep guard should have caught).
* `rejected_struct` > 0 shows the guard is firing. Expect a few per day from the 4b model.
* No pass killed at 1800 s.
