"""Batch 31 offline replay: python scripts/batch31_replay.py [--fast] -> docs/results/batch31/replay.json

Everything here is OFFLINE (repo at HEAD, git history, mocks); live results come from the 1650's
artifacts/learning_summary.json after it applies Batch 31.
"""

from __future__ import annotations

import ast
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

B30 = "f0517e213d"
SINCE = "2026-12-20"


def _git(*a: str) -> str:
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout


def harmful_keeps() -> Dict[str, Any]:
    from scripts.keep_audit_refactor import audit

    first = _git("rev-list", "-1", f"--before={SINCE}", "HEAD").strip()
    rows = audit(first)
    b30_date = _git("show", "-s", "--format=%cI", B30).strip()
    since_b30 = [r for r in rows if r["date"] > b30_date]
    led = json.loads((ROOT / "config/repair_ledger.json").read_text(encoding="utf-8"))
    return {"window": f"retained 'ether keep:' commits since {SINCE}", "retained": len(rows),
            "rejected": sum(r["rejected"] for r in rows),
            "since_batch30": {"retained": len(since_b30), "rejected": sum(r["rejected"] for r in since_b30),
                              "collateral": len(led.get("collateral") or []),
                              "genuine": len(since_b30) - sum(r["rejected"] for r in since_b30)
                              - len(led.get("collateral") or [])},
            "rejected_goals": [r["goal"] for r in rows if r["rejected"]]}


def guard_calibration() -> Dict[str, Any]:
    from core.agent import goal_source as gs, goal_supply as sup, refactor_guard as rg

    ruff = gs.ruff_bin()
    tiers = {"v3": list(sup.LINT_EXT_RULES_V3), "reserve1": list(sup.LINT_EXT_RESERVE[0]),
             "reserve2": list(sup.LINT_EXT_RESERVE[1])}
    out: Dict[str, Any] = {}
    for tier, rules in tiers.items():
        goals = gs.lint_goals(ROOT, rules=rules)
        n = rej = 0
        why: Counter = Counter()
        for g in goals:
            orig = (ROOT / g["file"]).read_text(encoding="utf-8")
            fixed = subprocess.run([ruff, "check", "--fix", "--unsafe-fixes", "--select", g["rule"],
                                    "--stdin-filename", g["file"], "-"], input=orig, capture_output=True,
                                   text=True, cwd=ROOT).stdout
            if not fixed or fixed == orig:
                continue
            try:
                r = rg.check(ast.parse(orig), ast.parse(fixed), g, rel=g["file"])
            except SyntaxError:
                continue
            n += 1
            if r:
                rej += 1
                why[g["rule"]] += 1
        out[tier] = {"goals": len(goals), "ruff_fixable": n, "guard_rejects_correct_fix": rej,
                     "by_rule": dict(why)}
    # measured on the pre-calibration guard (the 2026-12-30 morning repair patch) with the same procedure
    out["before_calibration"] = {"v3": {"ruff_fixable": 51, "guard_rejects_correct_fix": 14,
                                        "by_rule": {"SIM103": 12, "C401": 1, "C408": 1}},
                                 "reserve1": {"ruff_fixable": 43, "guard_rejects_correct_fix": 8,
                                              "by_rule": {"FURB192": 2, "RUF046": 3, "FURB188": 3}}}
    return out


def supply_after_repairs() -> Dict[str, Any]:
    os.environ["ETHER_REPAIR_LEDGER"] = "1"
    from core.agent import goal_source as gs, goal_supply as sup, repair_ledger, test_growth as tg

    out: Dict[str, Any] = {}
    for tier, rules in (("v3", sup.LINT_EXT_RULES_V3), ("reserve1", sup.LINT_EXT_RESERVE[0]),
                        ("reserve2", sup.LINT_EXT_RESERVE[1])):
        goals = gs.lint_goals(ROOT, rules=list(rules))
        out[tier] = {"goals": len(goals), "repair_protected": sum(repair_ledger.blocks(ROOT, g) for g in goals)}
    os.environ["ETHER_TEST_GROWTH"] = "1"
    cands = tg.candidates(ROOT)
    known = cands[:2]  # live: 2 open grow goals, both exhausted
    data = {"goals": {g["id"]: g for g in known}, "done": [], "dropped": {},
            "tries": {g["id"]: gs.MAX_TRIES for g in known}}
    os.environ.pop("ETHER_GROW_SUPPLY_V2", None)
    v1 = tg.supply(ROOT, data)
    os.environ["ETHER_GROW_SUPPLY_V2"] = "1"
    v2 = tg.supply(ROOT, data)
    new1 = [g for g in v1 if g["id"] not in data["goals"]]
    out["grow"] = {"eligible_targets": len(cands), "live_like_index": "2 open grow goals, both exhausted",
                   "supply_v1_new": len(new1), "supply_v2_new": len(v2),
                   "v2_ids": [g["id"] for g in v2]}
    return out


def grow_replay(n: int) -> Dict[str, Any]:
    """Model-free: synthesized characterization tests through the full test_growth gate in a scratch worktree."""
    for k in ("ETHER_GROW_ORACLE_V2", "ETHER_GROW_ORACLE_PROBE", "ETHER_GROW_MUTANT_FIX", "ETHER_TEST_GROWTH"):
        os.environ[k] = "1"
    from core.agent import test_growth as tg

    tmp = Path(tempfile.mkdtemp(prefix="b31grow"))
    w = tmp / "w"
    subprocess.run(["git", "worktree", "add", "--detach", str(w), "HEAD"], cwd=ROOT, capture_output=True)
    diff = subprocess.run(["git", "diff", "HEAD", "--binary"], cwd=ROOT, capture_output=True).stdout
    if diff:
        subprocess.run(["git", "apply"], cwd=w, input=diff, capture_output=True)
    for p in subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True,
                            text=True).stdout.split():
        if p.endswith(".py") or p.endswith(".json"):
            (w / p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / p, w / p)
    rows: List[Dict[str, Any]] = []
    try:
        os.environ["ETHER_GROW_ORACLE_PROVENANCE"] = "1"
        for g in tg.candidates(w)[:n]:
            text = tg.synth_test(w, g)
            if not text:
                rows.append({"id": g["id"], "stage": "no_synth"})
                continue
            v = tg.check(w, g, text, live_root=ROOT)
            rows.append({"id": g["id"], "stage": v.get("stage"), "killed": v.get("killed"),
                         "mutants": v.get("mutants"), "why": v.get("why")})
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(w)], cwd=ROOT, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
    kept = [r for r in rows if r.get("stage") == "kept"]
    return {"targets": len(rows), "kept": len(kept), "mutants": sum(int(r.get("mutants") or 0) for r in kept),
            "killed": sum(int(r.get("killed") or 0) for r in kept), "rows": rows,
            "live_model_tests_before": {"attempts": 24, "kept": 0, "stopped_at": "stable 24/24"}}


def provenance() -> Dict[str, Any]:
    from core.agent import test_growth as tg

    os.environ["ETHER_GROW_ORACLE_V2"] = "1"
    goal = {"file": "core/learning.py", "symbol": "hinted_arms"}
    out = {}
    for prov in ("0", "1"):
        os.environ["ETHER_GROW_ORACLE_PROVENANCE"] = prov
        rows = tg.probe_rows(ROOT, goal)
        out["on" if prov == "1" else "off"] = len({r["res"] for r in rows if not r.get("exc")})
    return {"hinted_arms_distinct_outputs": out}


def lab_power(sims: int = 60) -> Dict[str, Any]:
    """Simulated strategy lab decisions (Bernoulli keep streams, a look every 20 attempts, P=0.95, min 40/arm)."""
    from core.agent import learn_stats

    def run(pa: float, pb: float, rng: random.Random) -> str:
        ka = kb = na = nb = 0
        while na + nb < 240:
            for _ in range(10):
                na += 1
                ka += rng.random() < pa
                nb += 1
                kb += rng.random() < pb
            if min(na, nb) >= 40:
                p = learn_stats.p_better(kb, nb, ka, na, draws=3000)
                if p is not None and p >= 0.95:
                    return "B"
                if p is not None and p <= 0.05:
                    return "A"
        return "A_inconclusive"

    rng = random.Random(31)
    out = {}
    for label, pa, pb in (("null_4pct_vs_4pct", 0.04, 0.04), ("better_4pct_vs_10pct", 0.04, 0.10),
                          ("worse_10pct_vs_4pct", 0.10, 0.04)):
        res = Counter(run(pa, pb, rng) for _ in range(sims))
        out[label] = {k: round(v / sims, 3) for k, v in res.items()}
    return out


def main(argv: List[str]) -> int:
    t0 = time.time()
    fast = "--fast" in argv
    doc: Dict[str, Any] = {"generated_note": "offline replay on the Batch 31 tree; not live 1650 results"}
    doc["harmful_keeps"] = harmful_keeps()
    doc["guard_calibration"] = guard_calibration()
    doc["supply_after_repairs"] = supply_after_repairs()
    doc["provenance"] = provenance()
    doc["test_growth_synth_gate"] = grow_replay(4 if fast else 10)
    doc["strategy_lab_simulation"] = lab_power(20 if fast else 60)
    doc["secs"] = round(time.time() - t0, 1)
    out = ROOT / "docs/results/batch31/replay.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in doc.items() if k != "test_growth_synth_gate"}, indent=1)[:6000])
    g = doc["test_growth_synth_gate"]
    print("grow synth:", {k: g[k] for k in ("targets", "kept", "mutants", "killed")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
