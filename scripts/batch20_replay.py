"""Batch 20 replay: memory v2 offline, reply-format benchmark, lint reply caps, route floor.

Box only, no model call, no host access. Inputs: tests/fixtures/batch20/*.json (built from recorded host rows and
host commits on origin by --build) and the working tree.
  python scripts/batch20_replay.py [--build] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIX = ROOT / "tests" / "fixtures" / "batch20"
ROWS18 = ROOT / "tests" / "fixtures" / "batch18" / "rows.json"
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def _ts(s: Any) -> float:
    try:
        return datetime.fromisoformat(str(s).replace("_00:00", "+00:00").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _proxy_goal(gid: str, kind: Any, via: Any, file: Any = None) -> Dict[str, Any]:
    """What a recorded row tells about its goal: id words, kind, route (rows carry no error text)."""
    words = re.sub(r"^(fix_test_|lint_[A-Z0-9]+_)", "", gid)
    rule = gid.split("_")[1] if gid.startswith("lint_") else None
    return {"id": gid, "nodeid": "t::test_" + words, "kind": kind, "via": via or kind, "file": file,
            "rule": rule, "error": words.replace("_", " ")}


def build(ref: str = "gh/main") -> Dict[str, Any]:
    """Kept edits: each real keep in the recorded rows joined to the host commit that landed it (<= 30 min)."""
    rows = json.loads(ROWS18.read_text())
    keeps = [r for r in rows
             if r.get("kind") == "pass" and r.get("tests_ok") and r.get("goal_kind") in ("fix_test", "lint")]
    log = subprocess.run(["git", "log", ref, "--author=ether-exe", "--format=%H %at", "--", "core", "scripts", "gems"],
                         cwd=ROOT, capture_output=True, text=True).stdout.split()
    commits = sorted((int(log[i + 1]), log[i]) for i in range(0, len(log) - 1, 2))
    out = []
    used = set()
    for r in keeps:
        t = _ts(r["ts"])
        hit = next((c for c in commits if t - 120 <= c[0] <= t + 1800 and c[1] not in used), None)
        if not hit:
            continue
        used.add(hit[1])
        diff = subprocess.run(["git", "show", "--format=", "-U2", hit[1], "--", "*.py", ":!tests/**"], cwd=ROOT,
                              capture_output=True, text=True).stdout
        files = re.findall(r"^\+\+\+ b/(\S+)", diff, re.M)
        if not diff.strip() or not files:
            continue
        body = "\n".join(l for l in diff.splitlines() if l[:1] in "+-@ " and not l.startswith(("+++", "---")))
        out.append({"ts": r["ts"], "id": r["goal"], "kind": r["goal_kind"], "via": r.get("via") or r["goal_kind"],
                    "file": files[0], "sha": hit[1][:10], "diff": body[:1600]})
    FIX.mkdir(parents=True, exist_ok=True)
    (FIX / "kept_edits.json").write_text(json.dumps(out, indent=1))
    return {"keeps_in_rows": len(keeps), "joined": len(out)}


def _lib_row(k: Dict[str, Any]) -> Dict[str, Any]:
    from core.agent import exemplars

    g = _proxy_goal(k["id"], k["kind"], k["via"], k["file"])
    return {"id": k["id"], "kind": k["kind"], "via": k["via"], "file": k["file"], "symbol": "", "nodeid": g["nodeid"],
            "error_kind": None, "span": False, "tokens": exemplars._goal_tokens(g), "diff": k["diff"], "kept": True,
            "ts": k["ts"]}


def _idset(diff: str) -> set:
    return {t for l in diff.splitlines() if l[:1] in "+-" for t in _ID.findall(l)}


def _jac(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if (a | b) else 0.0


def memory(keeps: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    from core.agent import experience

    keeps = sorted(keeps, key=lambda k: _ts(k["ts"]))
    lib = [_lib_row(k) for k in keeps]
    # leave-one-out, chronological: retrieve from the keeps before edit i; is the top-1 closer than a random one?
    loo, rand, same_file = [], [], 0
    for i in range(1, len(keeps)):
        g = _proxy_goal(keeps[i]["id"], keeps[i]["kind"], keeps[i]["via"], keeps[i]["file"])
        got = experience.retrieve(ROOT, g, kk=1, rows=lib[:i])
        actual = _idset(keeps[i]["diff"])
        sims = [_jac(_idset(r["diff"]), actual) for r in lib[:i]]
        rand.append(sum(sims) / len(sims))
        if got:
            loo.append(_jac(_idset(got[0]["diff"]), actual))
            same_file += 1 if got[0]["file"] == keeps[i]["file"] else 0
    # hit rate + prompt cost on recorded real attempts, library = keeps before each attempt
    graded = [r for r in rows if r.get("goal_kind") in ("fix_test", "lint") and r.get("kind") in ("pass", "fail")]
    hits, chars, avoid_rows, n = 0, [], 0, 0
    prior: List[Dict[str, Any]] = []
    for r in sorted(graded, key=lambda x: _ts(x["ts"])):
        t = _ts(r["ts"])
        cur = [x for x in lib if _ts(x["ts"]) < t]
        g = _proxy_goal(r["goal"], r["goal_kind"], r.get("via"))
        got = experience.retrieve(ROOT, g, rows=cur) if cur else []
        rules = experience.avoid(g, prior)
        n += 1
        hits += 1 if got else 0
        avoid_rows += 1 if rules else 0
        blk = experience.block(got, rules, 900)
        if blk:
            chars.append(len(blk))
        prior.append(r)
    mean = (lambda xs: round(sum(xs) / len(xs), 4) if xs else None)
    return {"kept_edits": len(keeps), "loo_n": len(loo), "loo_top1_jaccard": mean(loo),
            "loo_random_jaccard": mean(rand), "loo_same_file": same_file,
            "attempts": n, "retrieval_hit_rate": round(hits / n, 4) if n else None,
            "avoid_rate": round(avoid_rows / n, 4) if n else None,
            "block_chars_mean": mean(chars), "block_tokens_mean_est": round(mean(chars) / 3.3) if chars else None,
            "block_tokens_max_est": round(max(chars) / 3.3) if chars else None}


SHAPES = {  # name -> reply (the shapes seen in recorded reply tails; synthetic bodies)
    "clean": "def f(x):\n    return x + 1\n",
    "fenced": "```python\ndef f(x):\n    return x + 1\n```\n",
    "prose_after": "def f(x):\n    return x + 1\n\nThe fix adds one to x so the test passes.\n",
    "prose_after_fenced": "```python\ndef f(x):\n    return x + 1\n```\n\nExplanation: the bug was...\n",
    "prose_before": "Here is the fixed function:\n\ndef f(x):\n    return x + 1\n",
    "explain_then_cut": "The bug is in f: it returns x instead of x + 1. To fix it we need to change the return so",
    "cut_mid_function": "def f(x):\n    y = [x,\n",
    "notes_after_code_with_heading": "def f(x):\n    return x + 1\n\n### Notes\n- adds one\n",
    "bold_after": "def f(x):\n    return x + 1\n\n**Why:** off by one\n",
}


def fmt_bench() -> Dict[str, Any]:
    """Parse rate per mode on the reply shapes (synthetic). contract = Ollama cuts at the first stop sequence;
    json = the schema forces {"code": ...} (a cut-off JSON string is still recovered)."""
    from core.agent import goal_source as gs
    from core.agent import reply_format as rf

    goal = {"id": "g", "symbol": "f", "file": "m.py", "kind": "fix_test"}

    def ok(text: str) -> bool:
        try:
            return bool(gs.extract_edit(text, goal, repair=True).get("function"))
        except Exception:
            return False

    res: Dict[str, Dict[str, bool]] = {}
    for name, text in SHAPES.items():
        cut = text
        for s in rf.STOPS:
            j = cut.find(s)
            if j >= 0:
                cut = cut[:j + 1]
        code = text.split("def f", 1)
        js = json.dumps({"code": "def f" + code[1].split("\n\n")[0] if len(code) > 1 else text})
        if name in ("cut_mid_function", "explain_then_cut"):
            js = js[:-6]  # cut off by num_predict
        rf.CALL.update({"mode": "json"})
        res[name] = {"off": ok(text), "contract": ok(cut), "json": ok(rf.unwrap(js))}
        rf.CALL.clear()
    return {"shapes": res, **{m: sum(1 for v in res.values() if v[m]) for m in ("off", "contract", "json")},
            "n": len(res), **stop_false_positives()}


def stop_false_positives() -> Dict[str, Any]:
    """Would a stop sequence cut a correct reply? Every function / method in core/ and scripts/ as a reply."""
    import ast

    from core.agent import reply_format as rf

    n, bad, where = 0, 0, []
    for f in sorted(list((ROOT / "core").rglob("*.py")) + list((ROOT / "scripts").rglob("*.py"))):
        src = f.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seg = ast.get_source_segment(src, node) or ""
                n += 1
                if any(s in seg for s in rf.STOPS):
                    bad += 1
                    where.append(f"{f.relative_to(ROOT)}::{node.name}")
    return {"stop_fp_functions": n, "stop_fp_cut": bad, "stop_fp_examples": where[:5]}


def lint_caps() -> Dict[str, Any]:
    from core.agent import goal_source as gs

    out: Dict[str, Any] = {}
    for flag in ("0", "1"):
        os.environ["ETHER_LINT_REPLY_FIT"] = flag
        try:
            goals = gs.lint_goals(ROOT)
        except Exception as exc:
            return {"error": type(exc).__name__}
        caps = []
        for g in goals:
            try:
                caps.append((g["id"], bool(g.get("span")), gs.reply_tokens(ROOT, g), gs.fits_reply(ROOT, g)))
            except Exception:
                pass
        out[flag] = caps
    os.environ.pop("ETHER_LINT_REPLY_FIT", None)
    off = {c[0]: c for c in out["0"]}
    return {"lint_goals": len(out["1"]), "span_windows": sum(1 for c in out["1"] if c[1]),
            "cap_off_max": max((c[2] for c in out["0"]), default=0),
            "cap_on": sorted(c[2] for c in out["1"]),
            "raised": sum(1 for c in out["1"] if c[0] in off and c[2] > off[c[0]][2])}


def route_floor(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Live queue at 17:06 COT (learning_summary + host log): runnable per route, selectable 1."""
    from core.agent import goal_source as gs
    from core.agent import route_share

    per = {"sbfl": 33, "test_import": 16, "lint": 4, "test_import_assign": 1}
    graded = [r for r in rows if r.get("kind") in ("pass", "fail") and r.get("via")]
    thr = {"sbfl", "test_import", "lint"}
    old = gs._graded_rows
    gs._graded_rows = lambda root: graded  # type: ignore[assignment]
    try:
        res = {}
        for m in ("0", "4"):
            os.environ["ETHER_ROUTE_MIN_RUNNABLE"] = m
            left = gs.release_for_min_runnable(ROOT, set(thr), per)
            res[m] = {"selectable": sum(n for r, n in per.items() if r not in left),
                      "released": list(gs.ROUTE_RELEASED.get("released") or [])}
    finally:
        gs._graded_rows = old  # type: ignore[assignment]
        os.environ.pop("ETHER_ROUTE_MIN_RUNNABLE", None)
    alloc = route_share.allocate(graded, routes=set(per))
    return {"runnable_under_budget": sum(per.values()), "before": res["0"], "after": res["4"],
            "alloc": {r: {k: v for k, v in (a or {}).items() if k in ("target", "recent")} for r, a in alloc.items()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--json")
    a = ap.parse_args()
    out: Dict[str, Any] = {}
    if a.build or not (FIX / "kept_edits.json").is_file():
        out["build"] = build()
    rows = json.loads(ROWS18.read_text())
    keeps = json.loads((FIX / "kept_edits.json").read_text())
    out["memory"] = memory(keeps, rows)
    out["format"] = fmt_bench()
    out["lint"] = lint_caps()
    out["route_floor"] = route_floor(rows)
    text = json.dumps(out, indent=1, default=str)
    if a.json:
        Path(a.json).write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
