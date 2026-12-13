"""Batch 21 replay: test-growth supply, type goals, impact selection + reuse. Box only, no model call.

  python scripts/batch21_replay.py [--validate] [--json out.json]
--validate breaks sampled modules at import in a scratch git worktree and checks that every test file that
then fails is inside the impact-complete set (collection for 30 modules; one runtime run of the complement for 6).
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HOST_SECS_PER_FILE = 19.2  # host_main.json real_queue.secs_per_file at 19:07 COT 2026-12-09 (measured on the 1650)


def growth() -> Dict[str, Any]:
    from core.agent import test_growth as tg

    t = time.monotonic()
    c = tg.candidates(ROOT)
    t_c = time.monotonic() - t
    t = time.monotonic()
    muts = [len(tg.mutants((ROOT / g["file"]).read_text(encoding="utf-8"), g["symbol"])) for g in c]
    return {"candidates": len(c), "mutants": sum(muts), "mutants_mean": round(sum(muts) / len(c), 2) if c else 0,
            "zero_mutant": muts.count(0), "scan_secs": round(t_c, 2), "mutant_secs": round(time.monotonic() - t, 2),
            "examples": [g["id"] for g in c[:5]]}


def types() -> Dict[str, Any]:
    from core.agent import type_goals as ty

    if not ty.available():
        return {"available": False}
    t = time.monotonic()
    g = ty.goals(ROOT)
    by: Dict[str, int] = {}
    for x in g:
        by[x["rule"]] = by.get(x["rule"], 0) + 1
    return {"available": True, "goals": len(g), "by_code": by, "secs": round(time.monotonic() - t, 1)}


def _goal_for(rel: str) -> Dict[str, Any]:
    from core.agent import goal_source as gs

    aff = gs.affected_tests(ROOT, rel)
    return {"id": "replay_" + rel, "file": rel, "test_file": aff[0] if aff else "", "kind": "fix_test"}


def impact_replay(files: List[str]) -> Dict[str, Any]:
    import os

    from core.agent import gate_stages, goal_source as gs, impact

    rows = []
    for rel in files:
        goal = _goal_for(rel)
        os.environ["ETHER_IMPACT"] = "off"
        guard = gs.guard_suite(ROOT, goal)  # the batch 9 guard
        os.environ["ETHER_IMPACT"] = "on"
        sel = impact.select(ROOT, goal, guard, gs.SMOKE)
        core = gate_stages.core_files(ROOT, goal, sel)
        rows.append({"file": rel, "guard": len(guard), "selected": len(sel), **dict(impact.LAST), "core": len(core)})
    os.environ.pop("ETHER_IMPACT", None)
    n = len(rows)
    used = [r for r in rows if r["used"] == "complete"]
    comp = [r for r in rows if r["complete"]]
    saved_sel = sum(r["guard"] - r["selected"] for r in used)
    reuse = sum(min(r["core"], r["selected"]) for r in rows)
    capped = [r for r in rows if r.get("used") == "capped"]
    return {"files": n, "complete_and_runnable": len(comp), "used_complete": len(used), "used_capped": len(capped),
            "capped_dropped_mean": round(sum(r.get("dropped", 0) for r in capped) / max(1, len(capped)), 2),
            "capped_filled_mean": round(sum(r.get("filled", 0) for r in capped) / max(1, len(capped)), 2),
            "guard_files_mean": round(sum(r["guard"] for r in rows) / n, 2),
            "impact_files_mean": round(sum(r["n_impact"] for r in rows) / n, 2),
            "missed_by_guard_mean": round(sum(r["missed_by_guard"] for r in rows) / n, 2),
            "files_with_missed_tests": sum(1 for r in rows if r["missed_by_guard"]),
            "selection_files_saved_per_full_run_mean": round(saved_sel / n, 2),
            "reuse_files_saved_per_full_run_mean": round(reuse / n, 2),
            "est_secs_saved_per_full_run": round((saved_sel + reuse) / n * HOST_SECS_PER_FILE, 1),
            "rows": rows}


def _scratch() -> Path:
    wt = Path(tempfile.gettempdir()) / "ether_b21_impact"
    if not wt.exists():
        subprocess.run(["git", "worktree", "add", "-q", "--detach", str(wt), "HEAD"], cwd=ROOT, check=True)
    for p in (ROOT / "core" / "agent").glob("*.py"):  # the working tree's versions (uncommitted batch work)
        (wt / "core" / "agent" / p.name).write_bytes(p.read_bytes())
    return wt


def _collect_errors(wt: Path) -> set:
    out = subprocess.run([sys.executable, "-m", "pytest", "--co", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
                          "tests"], cwd=wt, capture_output=True, text=True, timeout=300).stdout
    return {ln.split(" ", 1)[1].split(" ")[0] for ln in out.splitlines() if ln.startswith("ERROR ")}


def validate(seed: int = 21) -> Dict[str, Any]:
    from core.agent import impact

    wt = _scratch()
    g = impact.graph(wt)
    mods = sorted(f for f in g["files"] if f.startswith("core/") and not f.endswith("__init__.py")
                  and any(t in g["tests"] for t in (g["rdeps"].get(f) or ())))
    rnd = random.Random(seed)
    sample = rnd.sample(mods, min(30, len(mods)))
    base_err = _collect_errors(wt)
    misses, checked, failing = [], 0, 0
    for rel in sample:
        p = wt / rel
        orig = p.read_text(encoding="utf-8")
        p.write_text('raise ImportError("impact probe")\n' + orig, encoding="utf-8")
        try:
            errs = _collect_errors(wt) - base_err
        finally:
            p.write_text(orig, encoding="utf-8")
        allowed = set(impact.impact(wt, rel)["all"])
        failing += len(errs)
        checked += 1
        misses += [(rel, e) for e in sorted(errs) if e not in allowed]
    # runtime: break 6 modules at once; run every test file outside their impact sets; any new failure = a miss
    six = sample[:6]
    allowed_set: set = set()
    for rel in six:
        allowed_set |= set(impact.impact(wt, rel)["all"])
    rest = [t for t in g["tests"] if t not in allowed_set]
    origs = {rel: (wt / rel).read_text(encoding="utf-8") for rel in six}
    try:
        for rel in six:
            (wt / rel).write_text('raise ImportError("impact probe")\n' + origs[rel], encoding="utf-8")
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
                              "-rf", *rest], cwd=wt, capture_output=True, text=True, timeout=1500).stdout
    finally:
        for rel, text in origs.items():
            (wt / rel).write_text(text, encoding="utf-8")
    probe_fail = sorted({ln.split(" ")[1].split("::")[0] for ln in run.splitlines()
                         if ln.startswith("FAILED ") and "impact probe" in ln})
    return {"collection_modules": checked, "collection_failing_files": failing, "collection_misses": misses[:10],
            "runtime_modules": six, "runtime_rest_files": len(rest), "runtime_probe_failures": probe_fail[:10],
            "runtime_tail": run.strip().splitlines()[-1] if run.strip() else ""}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--json")
    a = ap.parse_args()
    out: Dict[str, Any] = {"growth": growth(), "types": types()}
    keeps = json.loads((ROOT / "tests/fixtures/batch20/kept_edits.json").read_text())
    agent = {f.relative_to(ROOT).as_posix() for f in (ROOT / "core" / "agent").glob("*.py")
             if not f.name.startswith("_")}
    files = sorted({k["file"] for k in keeps} | agent)
    files = [f for f in files if (ROOT / f).is_file()]
    imp = impact_replay(files)
    out["impact"] = {k: v for k, v in imp.items() if k != "rows"}
    keys = ("file", "guard", "n_impact", "complete", "used", "missed_by_guard", "core", "dropped", "filled")
    out["impact_rows"] = [{k: r.get(k) for k in keys}
                          for r in imp["rows"]]
    if a.validate:
        out["validate"] = validate()
    text = json.dumps(out, indent=1, default=str)
    if a.json:
        Path(a.json).write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
