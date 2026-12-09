# Batch 15: stale spans. Replies to too-large targets are applied again

Built on origin/main a54b650c71 (batch 14 + winhide). The doctrine is unchanged: host_main.py is the single writer
under host_supervisor; the honest gate is a tool edit, the target test passing, and 0 regressions, with reward 0/1;
GTX 1650 + qwen3.5:4b, one model call at a time; every child process stays windowless (core/winhide.py).

## Problem

On the host, 11 of the last 12 graded attempts and all 8 lessons in artifacts/sota.json ended
"no edit: stale span". Across the whole committed learning_summary.json history (951 graded real attempts,
11 kept), **70 attempts (7.4%) on 20 goals** ended this way. That is a model call (175-240 s on the 1650) spent each
time with no chance of a keep.

## Root causes (found from the code and the git history)

A span goal (batch 6) is a 30-line window inside a function too large to rewrite. The scan stores the window as
line numbers plus the sha of its text, and the goal index (artifacts/goal_index.json, host only) persists it.
Every attempt showed the model the CURRENT lines start..end. apply() then compared them with the scan-time sha, so
any change to the file after the scan made every later reply unappliable, even though the model had edited exactly
what it was shown.

1. **The re-scan inherited the old target's span.** goal_source.scan() refreshed a goal with
   {**old, **new}. When a re-scan re-targeted the goal without a span, the old span survived on the new target.
   The new target might be another function (sbfl moved), another file, or the same function after it shrank and
   now fits a whole-function reply. Reproduced on this tree: fix_test_real_policy_writes_both_tables_once is
   seeded on core/pipeline.py Pipeline.run (span). A re-scan now targets Pipeline._credit_attempts (once also
   core/registry.py GemRegistry.register, because sbfl is not stable), but the merge keeps the Pipeline.run span.
2. **The file changed under a persisted span.** Host commit d0ce13e38e (Dec 8 05:25 Bogota, "1650 host_main")
   published a leaked, unkept edit that cut VerificationHandler.run in core/loop/handlers/verify.py from 217 lines
   to 23. The live tree held it before that commit. Fifteen tests in tests/test_loop_verify.py then failed as frame
   goals on that function. Their index entries still carried spans computed on the 217-line version, so the
   windows pointed at text that was gone, sometimes past the end of the file. e6d30aa2a7 restored the file, but the
   index kept those spans until each test file's shard was scanned again. 37 of the 70 stale rows are on these
   handler goals (41 of the 70 are from Dec 8).
3. Minor: the prompt read code from the live root while apply() edited the attempt's scratch worktree. With
   batch 13 these are byte-equal, but nothing guaranteed it.

## Changes

* core/agent/span_edit.py rebase(root, goal, fits) re-anchors the span on the code the attempt edits. It runs
  right before each try's prompt and never edits anything:
  * fresh: the window is unchanged, so it is kept.
  * relocated: the same text moved inside the function, found by an exact sha match, and the match is unique.
  * whole_function: the target now fits a whole-function reply, so the span is dropped and a normal
    function goal follows.
  * rewindowed: otherwise a window of the same size is placed at the anchor's offset from the def.

  The new sha is the sha of the text the model is shown, and that text is kept in span["text"]. apply() therefore
  still replaces exactly what the prompt showed. Set ETHER_SPAN_REBASE=0 to turn rebase off.
* span_edit.apply(): if the file changes between the prompt and apply, the shown text is relocated, first by exact
  match and then whitespace-normalised. This happens only for a single match inside the target function. Several
  matches, or one outside the target, are still refused with "stale span". Nothing ambiguous is ever applied.
* core/agent/goal_source.py merge_goal(): a re-scan takes every target-shape key (span, symbol_kind,
  alt_targets, targets, suspicion, large_target, missing) from the new classification only. Host bookkeeping
  is kept.
* build_prompt(..., code_root=croot): the code shown to the model is read from the attempt's scratch tree.
  reply_tokens is computed there too.
* core/agent/sota.py: each try rebases on croot after any earlier revert. On a "stale span" refusal there is one
  cheap re-prompt with the current text instead of burning the attempt. This is at most one extra model call per
  attempt, and nothing was applied.
* keep_guard, the gate (target + siblings + guard suite, 0 regressions), TreeGuard, the pregates and the winhide
  hook are untouched.

## Measurement: scripts/span_replay.py

This replays every recorded stale-span row from the committed learning_summary.json history. The host's goal index
is not in git, so each row's goal state is reconstructed from committed data:

* the seed entry (config/goal_seed.json);
* the goal classify_failure() builds on this tree, or, when the test passes here, on the tree origin held at the
  row's time. That second case is the host's published tree with the leaked verify.py, built in a temporary
  worktree.
* when no committed span exists, the prior index span is reconstructed: make_span on the pre-leak file, anchored on
  the test's assert evidence. These rows are flagged prior_reconstructed.

Fixture: tests/fixtures/batch15/stale_goals.json, built with --build-fixture. The target file is taken as origin held
it at the row's time. The simulated reply is the shown window, or the whole function, with one comment appended: a
real, compilable change. "Before" is batch 14's span_edit loaded from git a54b650c71. "After" is batch 15.
**This measures applicability only (the reply reaches the gate instead of being refused). It does not claim gate
passes; no model reply is regenerated.**

| | rows |
|---|---|
| graded rows in history | 951 |
| recorded "no edit: stale span" | 70 (20 goals) |
| reproduced as stale by the batch 14 code | **34** (6 from committed seed spans, 28 with a reconstructed prior span) |
| after batch 15: still stale | **0** |
| after batch 15: applicable (reach the gate) | **34 / 34** (28 via merge_goal -> whole function, 6 via rebase -> whole function) |
| ablation: rebase alone, batch 14 merge kept | 34 / 34 applicable |
| not reproduced offline | 36 |

The 36 rows not reproduced break down as follows:

* 23 apply cleanly under the reconstruction. These are the holdout rows, whose host sbfl targets differ from this
  tree; real_policy, where sbfl moved within the same file; and two early rows on the original file.
* 9 have no span in the reconstruction.
* 4 are on a test that passes here, with no failing host tree to rebuild.

They are not counted as fixed. Under the mechanisms above, both fixes cover them as well, but that is not measured.

Expected effect on the host (an estimate, not measured): 70 of 951 graded attempts (7.4%), and 11 of the last 12,
were burned before the gate. Those attempts now get a gate verdict. Each still needs the 4B model to write a passing
edit, so keeps go up only by the gate pass rate on those goals.

## Tests

* tests/test_batch15_span.py has 15 tests. They cover:
  * rebase: fresh, relocated, whole_function, rewindowed, no_target and the off switch;
  * apply relocation, exact and normalised;
  * refusal of an ambiguous match and of a match outside the target;
  * merge_goal;
  * build_prompt code_root;
  * the sota loop wiring;
  * a replay of three recorded host rows.
* The batch 11-15, host_supervisor and winhide tests all pass. The full-suite numbers are in the commit message and
  the hand-off report.

## Remaining gaps (ranked)

1. **Gate-level yield.** "regression" (267) and "tests_failed" (153) are now the biggest outcomes. The 4B model's
   edits break siblings. Next: a cheaper pre-gate (run the target test alone first), and regression-aware
   feedback on the retry.
2. **Baseline timeouts** (162 gate_aborted: baseline_timeout). The guard suite is too slow on the 1650 for
   verify-handler goals.
3. **Leaked edits reach origin.** d0ce13e38e published an unkept edit (batch 13 scratch worktrees prevent new
   ones, but the publish path should refuse code paths that are not in the host keep journal).
4. **sbfl instability.** The same failing test lands on different suspects across runs. Pin per goal or require
   agreement.
5. Syntax-broken replies (71 rows: unexpected indent, unclosed brackets) could get a deterministic repair pass
   before the gate.
