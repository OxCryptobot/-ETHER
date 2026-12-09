# Batch 12b: temperature, swarm gate, route caps (2026-12-06)

On top of batch 12 (`dc70007dec`, not on origin when this was written). Single writer, honest gate unchanged
(tool edit + target test + 0 regressions, reward 0/1), GTX 1650 + qwen3.5:4b, one model call at a time.

## Evidence (origin learning_summary.json, 5:07 PM Bogota Dec 6)

| Signal | Value |
|--------|-------|
| by_temp | T=0.0: 8 kept / 236; T=0.7: **0 / 183** |
| swarm | 236 attempts, 0 kept |
| swarm_shadow | 80 shadowed, 37 would reject, **0 of those would have been kept** |
| by_via | sbfl 0/316, frame 0/40, test_import_assign 0/7 |
| no_context | 5/277, 526 regressions (batch 12 demotes it) |
| recent no-attempts | `rejected: spoiler` from sbfl (not changed here; the sbfl throttle already starves it) |

## Fixes

1. **Temperature policy** (`core/agent/temp_policy.py`, `ETHER_TEMP_POLICY=1`). The `0,0.7` schedule stays, but a
   fix_test / lint attempt runs at 0.0 unless a draw lets it through: 10 % while fewer than 30 graded hot attempts
   exist; after that only if hot has >= 1 keep and a kept/attempt >= 0.8 x the T=0 rate (then 30 %); else 0, with one
   re-probe per 100 graded attempts. Today (0/183) hot is closed. Swarm: candidate 0 is always 0.0; a hot candidate is
   generated only when the same draw allows it (a closed lane costs no model call, `swarm` trace gets `temps`).
2. **Swarm shadow gate** (`ETHER_SWARM_GATE=1`). When the critics would reject a reply (record mode: the shadow
   verdict; mode 1: no valid candidate) and >= 30 rejected replies were gated with 0 kept among them, the test gate is
   skipped for it (`note: swarm blocked: <why>`, a miss, nothing applied). 10 % of rejections are gated anyway
   (audit); a kept audit or any kept rejected reply turns the gate off by itself. Skipped replies are marked
   `shadow_gate_skipped` and never counted as evidence. Logged per attempt in `trace.swarm_gate` and the trajectory
   (`swarm_gate` reason). Reversible: `ETHER_SWARM_GATE=0`.
3. **Route caps.** The batch 12 rule (N graded attempts, 0 kept -> one probe per 25 attempts) takes a per-route N
   from `ETHER_ROUTE_CAP_MAP` (host: `frame=40,test_import_assign=7`; others keep 250). 7 attempts is thin evidence,
   so a probe is kept and one keep lifts the throttle. If every open goal is throttled the pass idles and the refill
   ladder adds other goals; it does not fall back to a dead route.

## Targets (24 h after applying, with batch 12)

by_temp: T>0 attempts <= 10 % of graded; `last_24h.kept_per_attempt` > 2.6 %; swarm gate skips logged with
`rejected_kept` still 0; frame and test_import_assign <= 1 attempt per 26.

## Tests

`tests/test_batch12b_temp.py`, `tests/test_batch12b_gate.py`.
