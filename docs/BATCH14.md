# Batch 14: two more stub keeps restored, learning yield, capped SOTA score

Built on origin/main 3d8f0525d3 (batch 13 + a medic heartbeat). One commit per piece; nothing pushed.

## 1. `scripts/runner_register.py` `register()` (stub from host keep 0d08f1522e, Nov 23)

The keep for `fix_test_offbox_register_does_not_stamp_alive` replaced the body with a constant
(`{"ok": True, "note": "observe_only", ..., "runners": 0}`), so the 1650 never re-registered its GitHub runner
and always reported 0 runners. The pre-keep body is back, adapted: the Windows check is `_windows()` (testable
off Windows), `creationflags` is only passed on Windows, and a failed `config.cmd` launch is reported instead
of raised. The token is still redacted from the reported output. `tests/test_batch14_runner_register.py`
(5 tests) fails against the stub (1 failed, 4 errors there).

## 2. `scripts/ether_app.py` `spawn_writer()` (stub from host keep db94d13d9a, Nov 30)

Separate commit, minimal diff: the exact reverse of db94d13d9a's only code hunk (lines 49-50 back to the 30-line
body). No other line of ether_app.py changes. `tests/test_batch14_spawn_writer.py` (4 tests) fails against the
stub (3 failed). On origin, db94d13d9a is the only "1650 ..." commit that ever touched ether_app.py. The PC's
local commits are not on origin, so their overlap cannot be checked from here. If they edit `spawn_writer`
(around lines 46-80), the batch 13 reconcile stops with `code_conflict` and leaves the tree as it was.

## 3. Learning yield: per-route arm suspension and a windowed route cool-off

Live evidence (learning_summary.json, 2026-12-08): 950 real attempts, 11 kept, and the no_context arm with 443
pulls, 6 passes and 1045 regressed tests. Per route, the picture is different. On sbfl no_context broke
2.68 tests per pull and kept 0 of 288. On test_import it kept 6 of 131, which is 6 of the 11 keeps overall.
sbfl kept 0 of 472.

* `ETHER_BANDIT_ROUTE_SUSPEND=1` (host): every route keeps per-arm counts (`bandit4_<kind>.json` `routes`,
  backfilled once from trajectories.jsonl). An arm is suspended on a route when all of these hold:
  * it has at least `ETHER_BANDIT_ROUTE_MIN_N` (20) pulls there;
  * it breaks more than `ETHER_BANDIT_ROUTE_REG_RATE` (1.0) tests per pull;
  * it keeps no more often than the route as a whole.

  A suspended arm gets one probe every `ETHER_BANDIT_ROUTE_PROBE` (30) pulls on the route. When this rule is
  on, it replaces the batch 12 bucket-wide demotion. That demotion drops no_context everywhere, including
  test_import. Published as `bandit.fix_test_routes` / `bandit.lint_routes` in learning_summary.json.
* `ETHER_ROUTE_COOL_N=60` (host): a route whose last 60 graded attempts kept nothing is throttled under the
  existing probe rule (`ETHER_ROUTE_PROBE_EVERY`, 25). The batch 12 cap counted lifetime keeps, so a route
  that kept once never cooled again. If every known route is throttled, the route that ran least recently
  is released, so the host never stalls.

### Measured replay (`scripts/learning_replay.py`)

Rows: the 951 graded real attempts recovered from every committed `artifacts/learning_summary.json` `recent`
window (364 commits, deduplicated by ts and goal; `tests/fixtures/batch14/graded_rows.json`), 2026-11-22 to
2026-12-08. They match the live 950 / 11. Rows are walked in time order. Rule state is built only from rows that
ran. A throttled route's row is skipped (its GPU time goes elsewhere). A suspended arm's row is either skipped
("filter") or replaced by the route's live arms' mean outcome ("dm").

| policy | attempts run | kept | regressions | regressions / keep | kept / attempt |
|---|---|---|---|---|---|
| recorded (batch 11 on the PC) | 951 | 11 | 1318 | **119.8** | 0.0116 |
| batch 12 rules (bucket demotion + cap 250) | 424 | 5 | 243 | 48.6 | 0.0118 |
| batch 14 arm suspension only (filter) | 692 | 11 | 606 | 55.1 | 0.0159 |
| batch 14 arm suspension only (dm) | 951 | 11.0 | 787.6 | 71.6 | 0.0116 |
| **batch 14 host defaults** (suspension + cool 60) | 366 | 9 | 279 | **31.0** | **0.0246** |

The cool-off decides most of it: sbfl is cooled after 60 empty attempts. Arm suspension alone keeps all 11
keeps and removes 40-54% of the regressions. Caveat: skipped rows assume the freed attempts yield like the rows
that ran. That is an estimate, not a measurement of new attempts.

## 4. Capped SOTA score

`sota.json` lists 104 kept ids:
* 80 filler (76 `describe_*` and 4 constant ids);
* 12 legacy ladder (spoiler prompts);
* 12 fix_test / lint, 5 of them the stub keeps traced in batch 12c and 14:
  `fix_test_offbox_register_does_not_stamp_alive`, `fix_test_spawn_writer_observe`,
  `fix_test_pipeline_plan_failure`, `fix_test_evolve_cycle_does_not_write_attach`,
  `lint_F821_verify_VerificationHandler_run`.

`sota.score()` (written to `sota.json` `score` each pass) counts real goals plus non-real goals up to
`ETHER_SOTA_FILLER_SHARE` of the score (host 0.2). When capped, reverted stub keeps count 0. With the host
default, the live score goes from 104 (6.7% real) to 8 (7 real + 1 capped non-real, 87.5% real). describe seeding
also stops once the cap is reached. The code default (1.0) keeps the batch 1-13 count.

## 5. Flags

See docs/FLAGS.md "Batch 14". Code defaults leave behaviour as it was; config/host_defaults.json turns on
`ETHER_BANDIT_ROUTE_SUSPEND=1`, `ETHER_ROUTE_COOL_N=60` and `ETHER_SOTA_FILLER_SHARE=0.2`.
