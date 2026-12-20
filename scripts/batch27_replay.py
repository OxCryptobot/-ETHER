"""Offline Batch 27 benchmark / replay: measures all 4 Batch 27 pillars on the live repo & artifacts."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    from core.agent import infra_backoff, ollama_heal, route_ledger, sampling
    from scripts import host_selfcheck

    # 1. Pillar 1: Rich HTTPError formatting + bounded Ollama heal simulation
    sample_err = urllib.error.HTTPError(
        url="http://127.0.0.1:11434/api/chat",
        code=500,
        msg="Internal Server Error",
        hdrs={},  # type: ignore[arg-type]
        fp=io.BytesIO(json.dumps({"error": "llama runner process has terminated: exit status 2"}).encode()),
    )
    old_note = f"infra: {type(sample_err).__name__}"
    new_note = f"infra: {ollama_heal.format_infra_error(sample_err)}"

    os.environ["ETHER_OLLAMA_HEAL"] = "1"
    with tempfile.TemporaryDirectory() as td:
        attempts = 0

        def sim_call(prompt: str, ctx: int) -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise sample_err
            return "recovered"

        healed = ollama_heal.call_with_heal(sim_call, "a" * 7000, 4096, root=Path(td)) == "recovered"

    # 2. Pillar 2: Poison-goal infra backoff simulation (14-cycle 7h stall -> 2 tries then cooled)
    os.environ["ETHER_INFRA_BACKOFF"] = "1"
    os.environ["ETHER_INFRA_BACKOFF_N"] = "2"
    os.environ["ETHER_INFRA_BACKOFF_S"] = "3600"
    with tempfile.TemporaryDirectory() as td:
        t0 = 1_700_000_000.0
        wasted_before = 14  # Dec 19 02:12-09:12 COT repeated HTTPError cycles on same goal
        wasted_after = 0
        for tick in range(wasted_before):
            now = t0 + tick * 1800
            if "poison_goal" in infra_backoff.cooling_goals(Path(td), now=now):
                continue
            wasted_after += 1
            infra_backoff.record_infra(Path(td), "poison_goal", new_note, now=now)

    # 3. Pillar 3: Low-memory host_selfcheck AST vs in-process timing & module parity
    t_ast0 = time.monotonic()
    ast_res = host_selfcheck.check_imports_ast(ROOT)
    ast_ms = round((time.monotonic() - t_ast0) * 1000, 1)

    t_iso0 = time.monotonic()
    iso_res = host_selfcheck.check_imports_isolated(ROOT)
    iso_ms = round((time.monotonic() - t_iso0) * 1000, 1)

    # 4. Pillar 4a: Bandit-seeded route_ledger + ETHER_ROUTE_RETIRE_N=150 on live artifacts/learning_summary.json
    ls = json.loads((ROOT / "artifacts" / "learning_summary.json").read_text(encoding="utf-8"))
    live_routes = (ls.get("learn_stats") or {}).get("routes") or {}
    bandit_routes = (ls.get("bandit") or {}).get("fix_test_routes") or {}
    bcounts = {}
    for via, r in bandit_routes.items():
        cells = (r or {}).get("arms") or {}
        bcounts[via] = {
            "n": sum(int((c or {}).get("n") or 0) for c in cells.values()),
            "passes": sum(int((c or {}).get("passes") or 0) for c in cells.values()),
        }
    base = {"schema": 1, "total_graded": 1265, "routes": {
        v: {"n": int(c["n"]), "kept": int(c["kept"]), "last_at": 1265 - int(c["since_last"]), "retired_ever": False}
        for v, c in live_routes.items()
    }}
    retired_before = sorted(v for v, c in live_routes.items() if c.get("retired"))
    seeded = route_ledger.merge_bandit_seed(base, bcounts, n_min=150)
    retired_after = sorted(
        v for v, c in seeded["routes"].items()
        if (c.get("retired_ever") or int(c["n"]) >= 150) and int(c["kept"]) == 0
    )
    zero_keep_attempts_retired = sum(int(live_routes[v]["n"]) for v in retired_after if v in live_routes)

    # 4b. Duplicate-reply escape coverage from live learn_stats
    dup_7d = (ls.get("learn_stats") or {}).get("dup_share_7d") or {}

    out = {
        "batch": 27,
        "pillar1_ollama_heal": {
            "old_note": old_note,
            "new_note": new_note,
            "reduced_ctx_recovered": healed,
            "calls_needed": attempts,
        },
        "pillar2_infra_backoff": {
            "simulated_ticks_7h": wasted_before,
            "poison_attempts_before": wasted_before,
            "poison_attempts_after": wasted_after,
            "wasted_cycles_avoided": wasted_before - wasted_after,
            "reduction_pct": round((1 - wasted_after / wasted_before) * 100, 1),
        },
        "pillar3_selfcheck_light": {
            "ast_ok": ast_res["ok"],
            "ast_checked": ast_res["checked"],
            "ast_modules": ast_res["modules"],
            "ast_ms": ast_ms,
            "isolated_ok": iso_res["ok"],
            "isolated_mode": iso_res.get("mode"),
            "isolated_ms": iso_ms,
        },
        "pillar4_route_seed_and_dup_escape": {
            "retired_before": retired_before,
            "retired_after_seed_n150": retired_after,
            "sbfl_n_before": int((live_routes.get("sbfl") or {}).get("n") or 0),
            "sbfl_n_after_bandit_seed": int((seeded["routes"].get("sbfl") or {}).get("n") or 0),
            "window_attempts_on_retired_routes": zero_keep_attempts_retired,
            "live_dup_share_7d": dup_7d,
            "escape_temp_default": sampling.dup_escape_temp(),
        },
    }

    dest = ROOT / "docs" / "results" / "batch27" / "replay.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
