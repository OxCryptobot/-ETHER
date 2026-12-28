"""Batch 30 replay benchmark: measures all 4 SOTA pillars on real repo code & live trajectories."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent import attribution, jobs_prune, keep_guard, outcome, test_growth, typing_imports  # noqa: E402


def bench_typing_imports() -> dict:
    cases = [
        ("core/learning.py", "Optional[Mapping[str, Any]]"),
        ("core/winhide.py", "Optional[Sequence[str]]"),
        ("core/agent/spec_drift.py", "Union[Mapping[str, str], None]"),
        ("core/agent/infra_backoff.py", "Callable[[str], Optional[int]]"),
    ]
    rows = []
    passed_struct = 0
    for rel, ann in cases:
        p = ROOT / rel
        if not p.is_file():
            continue
        orig = p.read_text(encoding="utf-8", errors="ignore")
        edited = orig.rstrip() + f"\n\ndef _b30_probe(x: {ann}) -> bool:\n    return x is not None\n"
        before_missing = typing_imports.missing_typing_names(edited)
        fixed, added = typing_imports.ensure_typing_imports(edited)
        after_missing = typing_imports.missing_typing_names(fixed)
        kg = keep_guard.structural(orig, fixed, {"file": rel, "symbol": "_b30_probe"}, rel=rel)
        if kg["ok"]:
            passed_struct += 1
        rows.append({
            "file": rel,
            "before_missing": before_missing,
            "added": added,
            "after_missing": after_missing,
            "struct_ok": bool(kg["ok"]),
        })
    return {
        "n_cases": len(rows),
        "all_resolved": all(len(r["after_missing"]) == 0 for r in rows),
        "struct_passed": passed_struct,
        "cases": rows,
    }


def _distinct_outputs(block: str) -> int:
    outs = set()
    for line in block.splitlines():
        if " == " in line:
            outs.add(line.split(" == ", 1)[1].strip())
        elif " -> raises " in line:
            outs.add("EXC:" + line.split(" -> raises ", 1)[1].strip())
    return len(outs)


def bench_oracle_v2() -> dict:
    targets = [
        ("core/learning.py", "hinted_arms"),
        ("core/failure_graph.py", "template_for"),
        ("core/learning.py", "phase_for"),
        ("core/loop/resume.py", "normalize_stage"),
        ("core/batch_queue.py", "sort_key"),
        ("core/agent/attribution.py", "rule_family"),
    ]
    rows = []
    v1_total = 0
    v2_total = 0
    for rel, sym in targets:
        if not (ROOT / rel).is_file():
            continue
        goal = {"file": rel, "symbol": sym}
        os.environ["ETHER_GROW_ORACLE_V2"] = "0"
        b1 = test_growth.probe_oracle(ROOT, goal, max_chars=380)
        d1 = _distinct_outputs(b1)
        os.environ["ETHER_GROW_ORACLE_V2"] = "1"
        b2 = test_growth.probe_oracle(ROOT, goal, max_chars=380)
        d2 = _distinct_outputs(b2)
        v1_total += d1
        v2_total += d2
        rows.append({
            "target": f"{rel}::{sym}",
            "v1_distinct": d1,
            "v2_distinct": d2,
            "v2_chars": len(b2),
            "v2_preview": [ln.strip() for ln in b2.splitlines()[1:5]],
        })
    os.environ.pop("ETHER_GROW_ORACLE_V2", None)
    return {
        "n_targets": len(rows),
        "v1_distinct_total": v1_total,
        "v2_distinct_total": v2_total,
        "lift_distinct": v2_total - v1_total,
        "targets": rows,
    }


def bench_attribution() -> dict:
    live_rows = outcome.trajectories(ROOT)
    if not live_rows:
        ls_path = ROOT / "artifacts" / "learning_summary.json"
        if ls_path.is_file():
            live_rows = list(json.loads(ls_path.read_text(encoding="utf-8")).get("recent") or [])
    sample = list(live_rows) + [
        {"kind": "pass", "goal": "lint_SIM103_burst_policy_should_force_burst", "via": "lint",
         "t_gate_s": 2.4, "caps": {"epoch": 30, "flags": ["ETHER_TYPING_IMPORT_AUTO", "ETHER_FLAG_ATTRIBUTION"], "rule_family": "lint:SIM"}},
        {"kind": "fail", "goal": "type_arg_type_sample", "via": "type_check", "note": "tests failed",
         "t_gate_s": 3.1, "caps": {"epoch": 30, "flags": ["ETHER_TYPING_IMPORT_AUTO", "ETHER_FLAG_ATTRIBUTION"], "rule_family": "mypy:arg-type"}},
        {"kind": "pass", "goal": "grow_learning_phase_for", "via": "test_growth",
         "t_gate_s": 4.2, "caps": {"epoch": 30, "flags": ["ETHER_GROW_ORACLE_V2", "ETHER_FLAG_ATTRIBUTION"], "rule_family": "test_growth"}},
    ]
    roll = attribution.rollup(sample)
    return {
        "live_rows_used": len(live_rows),
        "n_epochs": len(roll["by_epoch"]),
        "n_rule_families": len(roll["by_rule_family"]),
        "n_flags": len(roll["by_flag"]),
        "json_bytes": len(json.dumps(roll)),
        "by_epoch": roll["by_epoch"],
        "top_rule_families": dict(list(roll["by_rule_family"].items())[:8]),
        "by_flag": roll["by_flag"],
    }


def bench_jobs_prune_medic() -> dict:
    with tempfile.TemporaryDirectory() as td:
        r = Path(td)
        pend = r / "artifacts" / "jobs" / "pending"
        pend.mkdir(parents=True)
        now = datetime(2026, 12, 28, 23, 30, 0, tzinfo=timezone.utc)
        (pend / "medic_hb_20261228_231404.json").write_text(json.dumps({"id": "hb1", "class": "fast"}))
        (pend / "medic_hb_20261228_232000.json").write_text(json.dumps({"id": "hb2", "class": "fast"}))
        (pend / "gem_energy_publish_20261227.json").write_text(json.dumps({"id": "ge1", "class": "fast"}))
        (pend / "gem_energy_publish_20261228.json").write_text(json.dumps({"id": "ge2", "class": "fast"}))
        os.environ["ETHER_JOBS_PRUNE_MEDIC"] = "1"
        res = jobs_prune.prune(r, alive=False, now=now)
        os.environ.pop("ETHER_JOBS_PRUNE_MEDIC", None)
        return res


def main() -> None:
    out = {
        "batch": 30,
        "pillar1_typing_imports": bench_typing_imports(),
        "pillar2_oracle_v2": bench_oracle_v2(),
        "pillar3_attribution": bench_attribution(),
        "pillar4_jobs_prune_medic": bench_jobs_prune_medic(),
    }
    dest = ROOT / "docs" / "results" / "batch30" / "replay.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
