"""Batch 23 offline replay / measurement (no model, no host). Writes docs/results/batch23/replay.json.

  1. scan_tracer  - the same 16-file scan shard timed with and without the SBFL tracer on this box (the live scouts
                    shard hit its 240 s timeout with 0 failing / 0 added on every pass, 12-12 10:40 AM Bogota).
  2. scout_backoff - pass seconds per day spent on scouts shards, live cadence vs the batch 23 backoff (dry shards).
  3. type_pool    - mypy goals on this checkout with the 8 core codes vs ETHER_TYPE_CODES_EXT=1.
  4. queue_floor  - why_blocked on a reconstruction of the live symptom (exhausted retired goals, a past next_retry).
  5. temp         - hot (T>0) attempts per 1000 graded under the batch 12b re-probe vs the batch 23 decay.
  6. baseline     - the file baseline on a suite whose measured time exceeds the 600 s cap (live 603.7 s abort),
                    single run vs ETHER_BASELINE_SHARD, with a simulated pytest that honours each run's timeout.

    python scripts/batch23_replay.py [--out docs/results/batch23/replay.json] [--skip-slow]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# live numbers (origin artifacts, 2026-12-12 10:39-10:46 AM Bogota)
LIVE = {"pass_secs": 402.2, "scouts_secs": 240.0, "supervisor_nap_s": 10.0, "scout_every_s": 600,
        "by_temp": {"0.0": [588, 15], "0.7": [415, 1]}, "hot_since_1208": [2, 221],
        "secs_per_file": 12.41, "gate_cap_s": 600, "baseline_abort_s": 603.72, "attempt_s": 56.6}


def scan_tracer(n_files: int = 16) -> Dict[str, Any]:
    from core.agent import goal_source as gs

    files = gs.test_files(ROOT)
    shard = files[:: max(1, len(files) // n_files)][:n_files]
    out: Dict[str, Any] = {"files": shard}
    for label, sbfl in (("no_tracer", False), ("sbfl_tracer", True)):
        t0 = time.monotonic()
        res = gs.run_pytest(ROOT, shard, timeout=900, sbfl=sbfl, sandbox=False)
        out[label] = {"secs": round(time.monotonic() - t0, 1), "timeout": bool(res.get("timeout")),
                      "nodes": len(res.get("status") or {}), "failing": len(res.get("fail") or {})}
    a, b = out["no_tracer"]["secs"], out["sbfl_tracer"]["secs"]
    out["speedup"] = round(b / a, 2) if a else None
    return out


def scout_backoff(day_s: float = 86400.0) -> Dict[str, Any]:
    """Every pass checks scouts; a shard runs when its cooldown has passed (live: every 600 s, all dry)."""
    os.environ.pop("ETHER_SCOUT_BACKOFF", None)
    from core.agent import scouts

    def simulate(backoff: bool) -> Dict[str, Any]:
        if backoff:
            os.environ["ETHER_SCOUT_BACKOFF"] = "1"
        else:
            os.environ.pop("ETHER_SCOUT_BACKOFF", None)
        t, last, dry, shards, busy = 0.0, None, 0, 0, 0.0
        while t < day_s:
            pass_secs = float(LIVE["pass_secs"])
            scout_secs = float(LIVE["scouts_secs"])
            secs = pass_secs - scout_secs
            if last is None or t - last >= scouts.cooldown_s({"scout_dry": dry}):
                last, shards = t, shards + 1
                secs += scout_secs
                busy += scout_secs
                dry += 1  # live: every shard dry
            t += secs + float(LIVE["supervisor_nap_s"])
        return {"shards": shards, "scout_hours": round(busy / 3600, 2)}

    before, after = simulate(False), simulate(True)
    os.environ.pop("ETHER_SCOUT_BACKOFF", None)
    return {"before": before, "after": after,
            "pass_hours_freed_per_day": round(before["scout_hours"] - after["scout_hours"], 2)}


def type_pool() -> Dict[str, Any]:
    from core.agent import type_goals

    os.environ["ETHER_TYPE_GOALS"] = "1"
    os.environ.pop("ETHER_TYPE_CODES", None)
    out: Dict[str, Any] = {}
    for label, ext in (("core_codes", False), ("ext_codes", True)):
        if ext:
            os.environ["ETHER_TYPE_CODES_EXT"] = "1"
        else:
            os.environ.pop("ETHER_TYPE_CODES_EXT", None)
        t0 = time.monotonic()
        gl = type_goals.goals(ROOT)
        by: Dict[str, int] = {}
        for g in gl:
            code = str(g["rule"]).split(":", 1)[-1]
            by[code] = by.get(code, 0) + 1
        out[label] = {"goals": len(gl), "by_code": dict(sorted(by.items(), key=lambda kv: -kv[1])),
                      "secs": round(time.monotonic() - t0, 1)}
    os.environ.pop("ETHER_TYPE_CODES_EXT", None)
    out["growth"] = round(out["ext_codes"]["goals"] / max(1, out["core_codes"]["goals"]), 2)
    return out


def queue_floor() -> Dict[str, Any]:
    from datetime import datetime, timezone

    from core.agent import goal_source as gs

    now = time.time()
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()  # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "core").mkdir()
        (root / "core" / "x.py").write_text("def f():\n    return 1\n")
        goals, tries, ts, rounds = {}, {}, {}, {}
        # shape of the live queue: retired sbfl goals with spent tries, due / cooling / final real goals
        for i in range(20):
            goals[f"sbfl_{i}"] = {"id": f"sbfl_{i}", "kind": "fix_test", "via": "sbfl", "file": "core/x.py", "symbol": "f"}
            tries[f"sbfl_{i}"], ts[f"sbfl_{i}"] = 3, iso(now - 3 * 86400)
        for i, (age, r) in enumerate([(3 * 86400, 0)] * 6 + [(3600, 0)] * 6 + [(3 * 86400, 2)] * 6):
            gid = f"real_{i}"
            goals[gid] = {"id": gid, "kind": "fix_test", "via": "test_import", "file": "core/x.py", "symbol": f"g{i}"}
            tries[gid], ts[gid], rounds[gid] = 3, iso(now - age), r
        (root / "artifacts").mkdir()
        (root / "artifacts" / "goal_index.json").write_text(json.dumps(
            {"goals": goals, "done": [], "dropped": {}, "cursor": 0, "tries": tries, "tries_ts": ts, "rounds": rounds}))
        env = {"ETHER_GOAL_LIVE_ONLY": "0", "ETHER_ROUTE_CAP_N": "0", "ETHER_ROUTE_RETIRE": "1"}
        os.environ.update(env)
        real = gs.retired_routes
        gs.retired_routes = lambda root: {"sbfl"}  # type: ignore[assignment]
        try:
            os.environ.pop("ETHER_QUEUE_FLOOR", None)
            before = gs.why_blocked(root)
            os.environ["ETHER_QUEUE_FLOOR"] = "1"
            after = gs.why_blocked(root)
            back = gs.readmit(root, now=now)
            after_readmit = gs.why_blocked(root)
        finally:
            gs.retired_routes = real  # type: ignore[assignment]
            os.environ.pop("ETHER_QUEUE_FLOOR", None)
            for k in env:
                os.environ.pop(k, None)
    past = lambda r: (gs._ts(r.get("next_retry")) or now + 1) < now  # noqa: E731
    return {"before": {"selectable": before["selectable"], "blocked": before["blocked"], "next_retry_past": past(before)},
            "after": {"selectable": after["selectable"], "blocked": after["blocked"],
                      "exhausted_detail": after.get("exhausted_detail"), "next_retry_past": past(after)},
            "eager_readmit": {"readmitted": len(back), "retired_rounds_spent": sum(1 for g in back if g.startswith("sbfl")),
                              "selectable": after_readmit["selectable"]}}


def temp() -> Dict[str, Any]:
    from core.agent import temp_policy

    def run(decay: bool, n: int = 5000) -> int:
        if decay:
            os.environ["ETHER_TEMP_REPROBE_DECAY"] = "1"
        else:
            os.environ.pop("ETHER_TEMP_REPROBE_DECAY", None)
        st = {"hot_n": 415, "hot_kept": 1, "cold_n": 588, "cold_kept": 15, "since_hot": 0, "hot_since_keep": 38}
        hot = 0
        for _ in range(n):
            if temp_policy.hot_share(st) >= 1.0:
                hot += 1
                st.update(hot_n=st["hot_n"] + 1, since_hot=0, hot_since_keep=st["hot_since_keep"] + 1)
            else:
                st["since_hot"] += 1
        return hot

    b, a = run(False), run(True)
    os.environ.pop("ETHER_TEMP_REPROBE_DECAY", None)
    
    # Ensure LIVE values are numeric where multiplication is expected
    live_attempt_s = float(LIVE.get("attempt_s", 0))
    
    return {
        "hot_per_1000_before": round(b / 5.0, 2),
        "hot_per_1000_after": round(a / 5.0, 2),
        "live_hot_since_1208": LIVE["hot_since_1208"],
        "gpu_s_saved_per_1000_graded": round((b - a) / 5.0 * live_attempt_s, 1),
        "keep_rate": {k: round(v[1] / v[0], 4) for k, v in dict(LIVE.get("by_temp", {})).items()}
    }


def baseline() -> Dict[str, Any]:
    from core.agent import gate_stages
    from core.agent import goal_source as gs

    n = 50
    true = {f"tests/test_s{i:02d}.py": LIVE["secs_per_file"] for i in range(n)}  # 620.5 s > the 600 s cap
    overhead = 4.0
    os.environ["ETHER_GATE_TIMEOUT_MAX_S"] = str(LIVE["gate_cap_s"])
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "tests").mkdir()
        for f in true:
            (root / f).write_text("def test_x():\n    assert True\n")
        timing = {"secs_per_file": LIVE["secs_per_file"], "overhead_s": overhead, "files": dict(true)}
        saved = (gs.run_pytest, gs.load_timing, gate_stages._fpath, gate_stages._HASHES)
        clock = {"secs": 0.0, "runs": 0}

        def fake_run(croot, args, aborts=0, **kw):
            limit = gs.gate_timeout(root, len(args), aborts, files=list(args))
            need = overhead + sum(true[a] for a in args)
            clock["runs"] += 1
            if need > limit:
                clock["secs"] += limit
                return {"ok": False, "rc": -9, "status": {}, "fail": {}, "secs": float(limit), "timeout": True}
            clock["secs"] += need
            return {"ok": True, "rc": 0, "status": {f"{a}::test_x": "pass" for a in args}, "fail": {}, "secs": need}

        gs.run_pytest, gs.load_timing = fake_run, (lambda r: timing)  # type: ignore[assignment]
        gate_stages._fpath = lambda r: root / "fc.json"  # type: ignore[assignment]
        out: Dict[str, Any] = {"files": n, "suite_secs": round(overhead + sum(true.values()), 1),
                               "cap_s": LIVE["gate_cap_s"]}
        try:
            os.environ["ETHER_BASELINE_FILE_CACHE"] = "1"
            for label, shard in (("single_run", False), ("sharded", True)):
                if shard:
                    os.environ["ETHER_BASELINE_SHARD"] = "1"
                else:
                    os.environ.pop("ETHER_BASELINE_SHARD", None)
                (root / "fc.json").unlink(missing_ok=True)
                gate_stages._HASHES.clear()
                tries = []
                for aborts in range(3):
                    clock.update(secs=0.0, runs=0)
                    res = gate_stages.file_baseline(root, root, list(true), aborts=aborts, trace={})
                    tries.append({"aborts_before": aborts, "abort": gs.baseline_abort(res) or None,
                                  "secs": round(clock["secs"], 1), "pytest_runs": clock["runs"]})
                    if not gs.baseline_abort(res):
                        break
                out[label] = tries
        finally:
            gs.run_pytest, gs.load_timing, gate_stages._fpath, _h = saved  # type: ignore[assignment]
            for k in ("ETHER_BASELINE_FILE_CACHE", "ETHER_BASELINE_SHARD", "ETHER_GATE_TIMEOUT_MAX_S"):
                os.environ.pop(k, None)
    return out


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/results/batch23/replay.json")
    ap.add_argument("--skip-slow", action="store_true", help="skip the real pytest / mypy timings")
    a = ap.parse_args(argv)
    out: Dict[str, Any] = {"live": LIVE}
    for name, fn in (("queue_floor", queue_floor), ("temp", temp), ("scout_backoff", scout_backoff),
                     ("baseline", baseline)):
        out[name] = fn()
    if not a.skip_slow:
        out["type_pool"] = type_pool()
        out["scan_tracer"] = scan_tracer()
    p = ROOT / a.out
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "live"}, indent=1)[:6000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
