"""Batch 17: replay the recorded attempts under the lazy baseline (and the code-only cache key).

Data: every learning_summary.json "recent" row ever committed to origin (git history), de-duplicated by ts,
or a JSON list given with --rows. Nothing is re-run on the 1650; the numbers are a replay of recorded
outcomes with a cost model taken from the same recorded data:

* baseline seconds = the recorded secs of "already present" rows. Those attempts ran the guard-suite baseline
  and nothing else (no model call, no gate), so they are the one live measure of a host baseline.
* an attempt skips the baseline under lazy when its recorded outcome shows its edit never passed the target
  stage or never reached the gate: no reply / no function / no edit / duplicate / pre-gate blocks / prompt
  rejects / model infra / tests failed / siblings failed.
* regression and keep rows still pay the baseline (conservative: before batch 16 some "regression" rows also
  failed their own target and would now stop at the target stage).
* already-present rows pay a model call instead of nothing (the baseline still runs, after the target stage).
* baseline-abort rows (no model call, recorded) pay a model call on top, when the target passes.

Usage: python scripts/lazy_baseline_replay.py [--rows rows.json] [--since ISO] [--git-cache]
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = "artifacts/learning_summary.json"

SKIP = ("no edit", "no function", "duplicate reply", "gem blocked", "lsp blocked", "structure blocked",
        "swarm blocked", "rejected", "infra", "tests failed", "siblings failed", "keep guard")
NEED = ("regression",)


def _norm(note: str) -> str:
    return str(note or "").replace("_", " ").strip().lower()


def classify(row: Dict[str, Any]) -> str:
    note = _norm(row.get("note") or "")
    if row.get("kind") == "pass":
        return "keep"
    if note.startswith("already present"):
        return "present"
    if note.startswith("gate aborted"):
        return "abort"
    if note.startswith(NEED):
        return "need"
    if note.startswith(SKIP):
        return "skip"
    return "other"


def git_rows(root: Path = ROOT) -> List[Dict[str, Any]]:
    revs = subprocess.run(["git", "log", "--format=%H", "--", SUMMARY], cwd=root, capture_output=True,
                          text=True).stdout.split()
    rows: Dict[str, Dict[str, Any]] = {}
    for rev in revs:
        proc = subprocess.run(["git", "show", f"{rev}:{SUMMARY}"], cwd=root, capture_output=True)
        try:
            doc = json.loads(proc.stdout)
        except ValueError:
            continue
        for r in doc.get("recent") or []:
            if isinstance(r, dict) and r.get("ts"):
                rows[str(r["ts"])] = r
    return [rows[k] for k in sorted(rows)]


def _q(xs: List[float], q: float) -> Optional[float]:
    xs = sorted(xs)
    if not xs:
        return None
    return xs[min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))]


def replay(rows: List[Dict[str, Any]], baseline_s: Optional[float] = None,
           model_s: Optional[float] = None) -> Dict[str, Any]:
    rows = [r for r in rows if r.get("note") is not None]
    present = [float(r.get("secs") or 0) for r in rows if classify(r) == "present" and float(r.get("secs") or 0) > 0]
    b = baseline_s if baseline_s is not None else (statistics.median(present) if present else 0.0)
    nofn = [float(r.get("secs") or 0) for r in rows if _norm(r.get("note") or "").startswith("no function")]
    m = model_s if model_s is not None else max(0.0, (statistics.median(nofn) if nofn else b) - b)
    classes: Dict[str, int] = {}
    before = after = 0.0
    for r in rows:
        c = classify(r)
        classes[c] = classes.get(c, 0) + 1
        secs = float(r.get("secs") or 0)
        before += secs
        if c == "skip":
            after += max(0.0, secs - b)
        elif c == "present":
            after += secs + m
        elif c == "abort":
            after += secs + m
        else:
            after += secs
    n = len(rows)
    return {
        "rows": n,
        "classes": classes,
        "baseline_s_model": round(b, 1),
        "baseline_s_source": "median secs of %d already-present rows (baseline only)" % len(present)
        if baseline_s is None else "given",
        "baseline_s_p25_p75": [_q(present, 0.25), _q(present, 0.75)],
        "model_s_model": round(m, 1),
        "hours_before": round(before / 3600, 2),
        "hours_after": round(after / 3600, 2),
        "hours_saved": round((before - after) / 3600, 2),
        "secs_per_attempt_before": round(before / n, 1) if n else None,
        "secs_per_attempt_after": round(after / n, 1) if n else None,
        "attempts_per_day_gain": round(before / after, 3) if after else None,
        "baseline_runs_before": n,
        "baseline_runs_after": classes.get("need", 0) + classes.get("keep", 0) + classes.get("present", 0)
        + classes.get("abort", 0) + classes.get("other", 0),
    }


def _tree_ids(root: Path) -> List[Dict[str, Any]]:
    """Every origin commit: time, full tree id, code tree id (artifacts/ + memory/ left out)."""
    out = subprocess.run(["git", "log", "--first-parent", "--format=%H %ct", "HEAD"], cwd=root, capture_output=True,
                         text=True).stdout.split("\n")
    rows = []
    for line in out:
        if not line.strip():
            continue
        sha, ct = line.split()
        full = subprocess.run(["git", "rev-parse", f"{sha}^{{tree}}"], cwd=root, capture_output=True,
                              text=True).stdout.strip()
        ls = subprocess.run(["git", "ls-tree", sha], cwd=root, capture_output=True, text=True).stdout
        code = "|".join(x for x in ls.splitlines() if not x.endswith(("\tartifacts", "\tmemory")))
        rows.append({"t": int(ct), "full": full, "code": code})
    return sorted(rows, key=lambda r: r["t"])


def cache_replay(rows: List[Dict[str, Any]], root: Path = ROOT, ttl: float = 21600.0) -> Dict[str, Any]:
    """Pairs of attempts on the same goal within the TTL: on how many was origin's code unchanged between them,
    and on how many did the full tree (artifacts included) change anyway (= a batch 16 miss, a batch 17 hit)."""
    from datetime import datetime

    commits = _tree_ids(root)

    def at(ts: str) -> Optional[Dict[str, Any]]:
        try:
            t = datetime.fromisoformat(ts.replace("_00:00", "+00:00")).timestamp()
        except ValueError:
            return None
        best = None
        for c in commits:
            if c["t"] <= t:
                best = c
            else:
                break
        return best

    last: Dict[str, Dict[str, Any]] = {}
    pairs = same_code = full_changed = 0
    for r in rows:
        g, ts = r.get("goal"), str(r.get("ts") or "")
        c = at(ts)
        if not g or c is None:
            continue
        prev = last.get(g)
        if prev is not None:
            dt = (datetime.fromisoformat(ts.replace("_00:00", "+00:00"))
                  - datetime.fromisoformat(prev["ts"].replace("_00:00", "+00:00"))).total_seconds()
            if 0 <= dt <= ttl:
                pairs += 1
                if prev["c"]["code"] == c["code"]:
                    same_code += 1
                    if prev["c"]["full"] != c["full"]:
                        full_changed += 1
        last[g] = {"ts": ts, "c": c}
    return {"pairs_within_ttl": pairs, "same_code": same_code, "batch16_key_missed": full_changed,
            "note": "origin commit at each row's time stands in for the host HEAD (the host pulls every 5 min)"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows")
    ap.add_argument("--since", default="")
    ap.add_argument("--git-cache", action="store_true")
    a = ap.parse_args(argv)
    rows = json.loads(Path(a.rows).read_text(encoding="utf-8")) if a.rows else git_rows()
    out: Dict[str, Any] = {"all": replay(rows)}
    if a.since:
        sub = [r for r in rows if str(r.get("ts") or "") >= a.since]
        out["since"] = {"from": a.since, **replay(sub, baseline_s=out["all"]["baseline_s_model"],
                                                  model_s=out["all"]["model_s_model"])}
    if a.git_cache:
        out["cache_key"] = cache_replay(rows)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
