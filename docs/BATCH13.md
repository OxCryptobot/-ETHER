# Batch 13: self-sync, so the host never needs a human

Built on batch 12c. Branch order on top of origin/main: merge 12 + 12b, a restore commit (registry.py, ether_evolve.py,
verify.py back to their parents of a7424b5a32 / 9ac3bf84e4 / d0ce13e38e), 12c, then 13.
Code: `core/agent/attempt_tree.py`, `scripts/pull_recover.py` (`reconcile`), `scripts/pull_canary.py`,
`scripts/host_supervisor.py` (`git_sync`, `sync` / `quarantined` in supervisor.json), `scripts/host_main.py`
(scratch cleanup at pass start), `core/agent/sota.py` (attempts in the scratch tree), `core/agent/goal_source.py`
(timings always in the live root). Tests: `tests/test_batch13_attempt_tree.py`, `tests/test_batch13_sync.py`.

## (a) Attempts in a scratch worktree (`ETHER_ATTEMPT_WORKTREE`)

* `sota._attempt_real` / `_attempt_multi` run inside `attempt_tree.scratch(root)`. That is a `git worktree` of the live
  HEAD under `<tmp>/ether_attempt/<id>`, with the live tree's uncommitted tracked changes and untracked .py files
  copied in, so it matches the live code byte for byte.
* The prompt source, the edit, the pre-gates, the guard baseline, the gate, and the 12c keep guard all read and
  write the scratch tree. Host state stays in the live root: goal index, sota.json, bandit, ledger, and gate timings
  (`attempt_tree.live_root`).
* On keep only, `promote()` copies the changed files into the live checkout and commits them as **one host commit**,
  `ether keep: <goal>`, with only those paths. Each promote is journaled in `.git/ether_host_journal.json`
  (path -> content sha).
* After every attempt, the scratch tree is checked out back to its HEAD and cleaned. At every pass start,
  `cleanup()` prunes worktrees, removes stale or orphaned scratch trees, and resets ours. A pass killed mid-attempt
  leaves the live tree exactly as it was.
* If there is no git, or the worktree cannot be created, the attempt runs in place as before
  (`trace.attempt_tree = "unavailable: in place"`).

## (b) Self-reconciling pull (`ETHER_PULL_RECONCILE`, `scripts/pull_recover.reconcile`)

Each supervisor cycle runs these steps in order:

1. Abort a half-finished merge, rebase, cherry-pick or revert.
2. `fetch origin main` (with the gh token when there is one).
3. Dirty **host-owned** files are written to `artifacts/recovered/<ts>.patch` (gitignored), then checked out from
   HEAD. Host-owned means `artifacts/**` (the chat outbox included) and code files whose content is exactly what
   the host last wrote (journal).
4. Any other dirty tracked file is an **unknown human edit**. It goes into `git stash push -m "ether-quarantine <ts> (...)"`,
   is reported as `quarantined` (top level) and under `sync.stash` in supervisor.json, and the pull proceeds.
   Nothing is deleted. Get it back with `git stash list` and `git stash pop`.
5. Untracked files that the incoming commits would overwrite are moved to `artifacts/recovered/<ts>-untracked/`.
6. Fast-forward when not ahead. Otherwise `merge --no-edit origin/main`: artifact conflicts take origin's copy, and a
   code conflict aborts the merge (`note: code_conflict`, `conflicts: [...]`, counted in `pull_failures`).
7. The host's newest artifact bytes are put back. Host code edits from the patch are re-applied when they still apply
   (`git apply`, all or nothing).
8. Local-only commits (keeps, local merges, the owner's ether_app.py commits) are pushed `HEAD:main`, fast-forward
   only. This is skipped while pinned or with `ETHER_PULL_PUSH=0`.
9. `pull_failures` goes back to 0 on success. `artifacts/recovered/last_sync.json` holds the last report.

No step resets the branch. The reflog only shows `reset: moving to HEAD` entries from `git merge --abort`, which drops
a half merge and leaves HEAD where it was. The batch 11 `recover()` (which used `reset --keep`) and the batch 5
`host_pin.rollback` (`reset --keep`) are only reachable with reconcile off.

## (c) Canary (`scripts/pull_canary.py`)

* Before a merge that brings in code, the batch test set runs at the pre-pull HEAD. The set is
  `ETHER_CANARY_TESTS`, by default tests 11 / 12 / 12b / 12c / 13 plus test_host_supervisor. It runs in a clean env
  in the gate sandbox, and the result is cached per sha in `.git/ether_canary.json`.
* After the pull, `host_selfcheck --smoke` and the same set run again. A smoke failure, or any test id that fails now
  but did not fail before, is a regression.
* On a regression, every code path in the pulled range goes back to the pre-pull content as a new commit,
  `canary: revert pulled range <a>..<b> (...)`. The bad tip is pinned (`.git/ether_host_pin.json`, with the revert
  sha), and supervisor.json gets `sync.rollback` and `sync.pinned`. While pinned there is no merge onto the same code
  and no push.
* When origin's code moves, the revert commit is reverted (a new commit), the pin is cleared, the new origin is
  merged, and the canary runs again against the good baseline.

## Rollout

The host defaults turn on `ETHER_ATTEMPT_WORKTREE=1` and `ETHER_PULL_RECONCILE=1`. The running supervisor (old code)
pulls batch 13 with its own pull, sees its own files changed, and reloads into the new code. From then on it
reconciles by itself.
