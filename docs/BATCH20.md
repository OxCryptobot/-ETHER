# Batch 20: experience memory v2 + A/B, reply format lock, route floor

The honest gate is unchanged (target passes, 0 regressions, tool edit, reward 0/1). Everything here changes what
the 4B is shown, how its reply is shaped, or which goal runs next. It never changes what counts as a keep.
Numbers come from scripts/batch20_replay.py on recorded host rows (tests/fixtures/batch18/rows.json) and host
commits on origin. Estimates are labeled as estimates.

## Live state at the start (origin df9b5bbded, 17:55 COT 2026-12-09)
- The host pulled 2b34cee57b (batch 19). The supervisor restarted on it at 17:43 COT with no rollback, and health
  is ok (cycle 3, 0 failures, 0 pull failures).
- The nap after a pass with work is 10 s (next_in_s 10). The latest pass took 289 s, 282 s of it the sota stage.
  No prune or supply stage ran in that pass. No variant goals show up in the published artifacts yet.
- Gate: n 56, kept 0. Baseline cache: hit 7, lazy_skip 18, stored 30. Rejects by stage: target 12, full 1.
  Medians: model 28.5 s, baseline 99.4 s (13 runs), gate 37.5 s.
- Replies: n 19, cut off 5, repaired 4 (2 reached the gate, 0 kept), retried 4 (1 still unparsed).
- Real keeps: still 11 of 1,011 graded real attempts. The queue had 72 open goals, 17 selectable, 49 throttled by
  route, 6 exhausted (at 17:06 COT only 1 was selectable).

## 1. Experience memory v2 (core/agent/experience.py, ETHER_MEMORY_V2)
- **Retrieval.** It searches the gate-kept library (memory/learning/exemplars.json, private) for every goal kind.
  The score is v1's idf token overlap, plus same error kind (+0.1), same route (+0.06) and same file (+0.08).
  v1's leak rules still apply: never this goal, its node, its (file, symbol), or a diff that defines its symbol.
  Kept rows now record their route ("via").
- **Avoid rules.** The distinct failure notes from earlier tries on this goal become one-line rules, at most 3
  (for example "your reply had no complete function", "your edit deleted or stubbed code").
- **Size.** One block of at most 900 characters, inside the room the code context leaves. When v2 is on it
  replaces v1's show.
- **A/B.** The arm is sha1(goal id : prior tries) parity, so it is deterministic per attempt and about 50/50
  (1,000 of 2,000 in the test). "ctl" gets no memory at all. Rows log mem_ab, mem_shown, mem_avoid, mem_chars,
  target_pass and reply_format. learning_summary.memory_ab reports, per arm: n, kept, keep_rate, gate_reached,
  target_pass, shown and avoid_shown.

Offline (replay, 976 recorded real attempts, 11 real keeps joined to the host commits that landed them):

| measure | value |
|---|---|
| retrieval hit rate (at least one kept edit above MIN_SCORE, library = keeps before the attempt; proxy tokens from goal id and route, because rows carry no error text) | 50.5% |
| attempts with at least one avoid rule (earlier failures of the same goal) | 70.0% |
| block cost, mean / max (chars / 3.3, estimate) | 162 / 272 tokens |
| leave-one-out: identifier Jaccard of the top-1 retrieved kept diff vs the next real kept diff | 0.044 |
| same, random earlier kept diff | 0.052 |
| top-1 from the same file | 0 of 8 |

Honest reading: with 11 keeps from different files, retrieved kept diffs do **not** resemble later keeps more than
a random keep does. The few-shot part is unproven, and the avoid rules (70% coverage) are the more likely lever.
That is why v2 ships behind the A/B split and not as a blanket switch. About 200 graded attempts per arm are needed
to see a 1.1% → 2% keep-rate change (estimate). Until then, gate_reached and target_pass per arm are the faster
signals.

## 2. Reply format lock (core/agent/reply_format.py, ETHER_REPLY_FORMAT)
- **contract (host):** the prompt ends with "your reply must start with def NAME( and contain only ... No prose,
  no markdown fences". Ollama stop sequences end the reply at column-0 prose after a blank line ("Explanation",
  "This ", "Note", "The ", "###", "**") or at a closing fence followed by a blank line.
- **json:** Ollama structured output {"code": string}, parsed back. A reply cut off mid-JSON is still recovered,
  and anything that is not JSON falls back to the raw reply. This mode is off on the host because the react
  tool-turn format is not JSON.
- **Lint reply fit (ETHER_LINT_REPLY_FIT, on):** every lint goal used to get a 240-token reply cap. 40 of the 91
  recorded "no function" rows were 3 lint goals cut off mid-function. The cap now fits the function, and a function
  too large for any reply becomes a span window. On the current tree: caps 240 → 622 / 577 / 449 (the last as a
  span), 3 of 3 raised.

Measured:

| check | result |
|---|---|
| recorded unparseable real rows | 165 of 989 (16.7%): 91 no function (fix_test 51, lint 40) + 74 syntax |
| rows explained by the lint 240 cap (now fixed) | 40 → about 0 expected (estimate; all 3 lint goals now fit) |
| stop sequences vs every function in core/ and scripts/ used as a reply (would a correct reply be cut?) | 0 of 2,938 cut |
| synthetic reply shapes (clean, fenced, prose before / after, heading / bold after, cut mid-function, explain-then-cut) parsed: off / contract / json | 8 / 8 / 8 of 9 |

The existing extractors and the batch 18 repair already parse every shape in this synthetic set except
explain-then-cut (prose that uses up num_predict). Offline, the stops add tokens saved, not parses. The parse gain
must come from the contract line (the model starts with code). It can only be measured live, from gate.replies and
the rows' reply_format field. Expected: unparsed 16.7% → under 10% (estimate: the lint fix covers 4 points, the
contract the rest).

## 3. Route floor and the selectable metric (ETHER_ROUTE_MIN_RUNNABLE, host 4)
- why_blocked and learning_summary.real_queue now report runnable_under_budget (selectable + route-throttled, the
  goals that would run if routes had budget) and released_routes.
- While fewer than N goals are selectable, the throttled route closest to its share budget (smallest recent −
  target) is released.
- Replay of the 17:06 COT queue (runnable sbfl 33, test_import 16, lint 4, test_import_assign 1; shares from the
  recorded rows: lint target 0.30 / recent 0, test_import 0.33 / 0.96, sbfl 0.09 / 0, assign 0.29 / 0.04):
  selectable 1 → 5 (lint released), runnable under budget 54.
- Live at 17:55 COT, selectable had already recovered to 17 of 72 open. The floor only acts on a starved queue, so
  at today's numbers it does nothing.

## Flags (docs/FLAGS.md "Batch 20")
ETHER_MEMORY_V2, ETHER_MEMORY_AB, ETHER_MEMORY_K, ETHER_MEMORY_CHARS, ETHER_MEMORY_AVOID, ETHER_REPLY_FORMAT,
ETHER_LINT_REPLY_FIT, ETHER_ROUTE_MIN_RUNNABLE. Every feature has an off switch. Code defaults are off, except
ETHER_LINT_REPLY_FIT, which is a cap fix.

## Tests
tests/test_batch20.py (17 tests) covers: deterministic and balanced arms, leak-free retrieval ranking, avoid rules,
block caps, per-arm summary, unchanged prompts when off, a mock replay where memory turns a miss into a keep and the
arm is logged in rows and learning_summary, a control arm that sees no memory and whose wrong reply is reverted,
format modes and JSON fallback, _ask sending stop / format only on edit calls, stop sequences that never cut a repo
function, the contract prompt plus the logged trace, the lint cap, the route floor, real_queue fields, host defaults
and docs, and the replay fixture.
