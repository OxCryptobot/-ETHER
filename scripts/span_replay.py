"""Batch 15: replay the host's recorded "no edit: stale span" attempts against batch 14 vs batch 15 span handling.

What it measures: APPLICABILITY only (does a reply written against the code the prompt showed get applied, or is
it refused before the gate). It does not claim gate passes: a model reply is not re-generated here.

Inputs (all in git, nothing from the host's private state):
  rows   every graded row in the committed artifacts/learning_summary.json history (note kept), deduplicated
  goals  tests/fixtures/batch15/stale_goals.json: for each goal that ever ended "stale span", the committed seed
         entry (config/goal_seed.json) and the goal as classify_failure() builds it on the batch 14 tree
         (python scripts/span_replay.py --build-fixture re-runs the failing tests to rebuild it)
  files  the target file as published on origin at the row's time (git log -1 --before=ts), i.e. what the
         host's live tree held when it attempted the goal

Per stale row, the host's goal state is reconstructed as the scan left it: the batch 14 merge
{**seed, **scan} (the old target's span survives a re-target) for "before", batch 15 merge_goal() for "after".
The simulated reply is the window / function the prompt shows on that file with one comment appended to its
last line (a real, compilable change). before = batch 14 span_edit.apply (loaded from git a54b650c71);
after = batch 15 rebase() + apply_edit(). Rows the reconstruction cannot reproduce as stale are reported as such.

  python scripts/span_replay.py [--out FILE] [--base REV]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
import textwrap
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURE = ROOT / "tests" / "fixtures" / "batch15" / "stale_goals.json"
BATCH14 = "a54b650c71"
MARK = "  # replay"


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True).stdout


def rows_with_notes(rel: str = "artifacts/learning_summary.json") -> List[Dict[str, Any]]:
    """Every graded row of every committed learning_summary 'recent' window, note included, deduplicated."""
    seen: Dict[tuple, Dict[str, Any]] = {}
    for sha in _git("log", "--format=%H", "--", rel).split():
        try:
            data = json.loads(_git("show", f"{sha}:{rel}")) or {}
        except ValueError:
            continue
        for r in data.get("recent") or []:
            key = (r.get("ts"), r.get("goal"))
            if key not in seen and r.get("reward01") is not None:
                seen[key] = r
    return sorted(seen.values(), key=lambda r: str(r.get("ts") or ""))


def is_stale(row: Dict[str, Any]) -> bool:
    return "stale" in str(row.get("note") or "") and "span" in str(row.get("note") or "")


def _iso(ts: str) -> str:
    """'2026-12-08T14:08:37.193287_00:00' (summary key mangling) -> git --before value."""
    t = str(ts).replace("_", "+", 1) if "_" in str(ts) else str(ts)
    return t.split(".")[0] + ("+00:00" if "+" in t else "")


def file_at(rel: str, ts: str, ref: str = "HEAD") -> Optional[str]:
    sha = _git("log", "-1", "--format=%H", f"--before={_iso(ts)}", ref, "--").strip()
    if not sha:
        return None
    p = subprocess.run(["git", "-C", str(ROOT), "show", f"{sha}:{rel}"], capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else None


def batch14_span_edit():
    """core/agent/span_edit.py exactly as batch 14 shipped it (the 'before' arm)."""
    text = _git("show", f"{BATCH14}:core/agent/span_edit.py")
    if not text:
        return None
    tmp = Path(tempfile.mkdtemp(prefix="b14span_")) / "span_edit_b14.py"
    tmp.write_text(text, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("span_edit_b14", tmp)
    mod = importlib.util.module_from_spec(spec) if spec else None  # type: ignore[union-attr]
    if mod is not None and spec is not None and spec.loader is not None:
        spec.loader.exec_module(mod)
    return mod


def _marked(text: str) -> str:
    lines = text.split("\n")
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip():
            lines[i] = lines[i] + MARK
            break
    return "\n".join(lines)


def _tree(rel: str, text: str) -> Path:
    root = Path(tempfile.mkdtemp(prefix="b15replay_"))
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")
    return root


def before(old_mod, goal: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Batch 14: the span's lines of the current file are shown, the scan-time sha decides."""
    if not goal.get("span"):
        return {"ok": None, "reason": "no span (whole-function goal)"}
    root = _tree(goal["file"], text)
    shown = old_mod.span_text(root, goal)
    # a window past the end of a shrunk file shows nothing; the model still replies with some lines
    return old_mod.apply(root, goal, _marked(shown) if shown.strip() else "pass" + MARK)


def after(goal: Dict[str, Any], text: str) -> Dict[str, Any]:
    from core.agent import goal_source as gs
    from core.agent import span_edit

    root = _tree(goal["file"], text)
    g, info = span_edit.rebase(root, goal, fits=lambda x: gs.fits_reply(root, x)) if goal.get("span") else (
        goal, {"rebase": "none"})
    if g.get("span"):
        res = gs.apply_edit(root, g, {"function": "", "assigns": {}, "span": _marked(g["span"]["text"])})
    else:
        fn = gs._func_source(root / g["file"], g["symbol"])
        if not fn:
            return {"ok": False, "reason": "target missing", "rebase": info.get("rebase")}
        res = gs.apply_edit(root, g, {"function": _marked(textwrap.dedent(fn)), "assigns": {}})
    return {"ok": bool(res.get("ok")), "reason": res.get("reason"), "rebase": info.get("rebase")}


def reconstruct(entry: Dict[str, Any], new_merge: bool) -> Optional[Dict[str, Any]]:
    from core.agent.goal_source import merge_goal

    seed, scan = dict(entry.get("seed") or {}), entry.get("scan") or {}
    if entry.get("prior") and not seed.get("span"):
        seed = {**seed, **entry["prior"]}  # reconstructed index entry (flagged prior_reconstructed)
    if not seed and not scan:
        return None
    if not scan:
        return dict(seed)
    return merge_goal(seed, scan) if new_merge else {**seed, **scan}


def replay(rows: List[Dict[str, Any]], goals: Dict[str, Any], ref: str = "HEAD") -> Dict[str, Any]:
    old_mod = batch14_span_edit()
    stale = [r for r in rows if is_stale(r)]
    out: List[Dict[str, Any]] = []
    for r in stale:
        entry = goals.get(r["goal"]) or {}
        g_old, g_new = reconstruct(entry, False), reconstruct(entry, True)
        row = {"ts": r["ts"], "goal": r["goal"], "via": r.get("via")}
        entry = goals.get(r["goal"]) or {}
        g_old, g_new = reconstruct(entry, False), reconstruct(entry, True)
        if not isinstance(g_old, dict):
            out.append({**row, "case": "no_goal"})
            out[-1]["after"] = {"ok": None}
            continue
        if not isinstance(g_new, dict):
            out.append({**row, "case": "no_goal"})
            out[-1]["after"] = {"ok": None}
            continue
        text = file_at(g_old["file"], r["ts"], ref)
        if text is None:
            out.append({**row, "case": "no_file", "after": {"ok": None}})
            continue
        b = before(old_mod, g_old, text) if old_mod is not None else {"ok": None}
        text_new = file_at(g_new["file"], r["ts"], ref) if g_new["file"] != g_old["file"] else text
        a = after(g_new, text_new or "")
        a_rebase_only = after(g_old, text)  # ablation: batch 14 merge, batch 15 rebase + apply
        reproduced = b.get("reason") == "stale span"
        out.append({**row, "file": g_old["file"], "symbol": g_old["symbol"], "file_new": g_new["file"],
                    "symbol_new": g_new["symbol"], "reproduced": reproduced,
                    "prior_reconstructed": bool(entry.get("prior_reconstructed")),
                    "before": {"ok": b.get("ok"), "reason": b.get("reason")}, "after": a,
                    "after_rebase_only": a_rebase_only})
    rep = [x for x in out if x.get("reproduced")]
    return {
        "graded_rows": len(rows),
        "stale_rows_recorded": len(stale),
        "stale_goals": len({r["goal"] for r in stale}),
        "reproduced_stale_before": len(rep),
        "reproduced_committed_span": sum(1 for x in rep if not x["prior_reconstructed"]),
        "reproduced_reconstructed_prior": sum(1 for x in rep if x["prior_reconstructed"]),
        "after_rebase_only_applicable": sum(1 for x in rep if x["after_rebase_only"].get("ok")),
        "after_applicable": sum(1 for x in rep if x["after"].get("ok")),
        "after_stale": sum(1 for x in rep if x["after"].get("reason") == "stale span"),
        "after_other_refusal": Counter(str(x["after"].get("reason")) for x in rep if not x["after"].get("ok")
                                       and x["after"].get("reason") != "stale span"),
        "after_rebase": Counter(str(x["after"].get("rebase")) for x in rep),
        "not_reproduced": Counter(str(x.get("before", {}).get("reason") or x.get("case")) for x in out
                                  if not x.get("reproduced")),
        "rows": out,
    }


def _nodeid(seed: Dict[str, Any], gid: str) -> Optional[str]:
    if gid in seed and seed[gid].get("nodeid"):
        return seed[gid]["nodeid"]
    name = gid[len("fix_"):] if gid.startswith("fix_") else gid
    hit = _git("grep", "-n", f"def {name}(", "--", "tests").splitlines()
    return hit[0].split(":", 1)[0] + "::" + name if hit else None


def _classify(root: Path, nodeids: Dict[str, str]) -> Dict[str, Any]:
    """{goal id: (status, goal without error text)} for the tests run in root (that tree's own code)."""
    code = ("import json,sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
            "from core.agent import goal_source as gs\nroot=Path(sys.argv[1]); ids=json.loads(sys.argv[2])\n"
            "files=sorted({n.split('::',1)[0] for n in ids.values()})\n"
            "res=gs.run_pytest(root, files, timeout=900, sbfl=gs.sbfl_enabled())\nout={}\n"
            "for gid, nid in ids.items():\n"
            "    g=None\n"
            "    if nid in res['fail']:\n"
            "        g,_=gs.classify_failure(root, nid, res['fail'][nid], res.get('spectra'))\n"
            "    out[gid]=[res['status'].get(nid), {k:v for k,v in (g or {}).items() if k not in ('error','tractability')} or None]\n"
            "print('@@'+json.dumps(out))\n")
    p = subprocess.run([sys.executable, "-c", code, str(root), json.dumps(nodeids)], cwd=str(root),
                       capture_output=True, text=True, timeout=1800)
    line = [x for x in p.stdout.splitlines() if x.startswith("@@")]
    return json.loads(line[-1][2:]) if line else {}


def build_fixture(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Per stale goal: the seed entry, the scan on this tree, else the scan on the tree origin held at the goal's
    last stale row (the host's published tree; e.g. the leaked verify.py), and the prior span the index held."""
    from core.agent import goal_source as gs
    from core.agent import span_edit

    seed = json.loads((ROOT / gs.SEED).read_text(encoding="utf-8")).get("goals") or {}
    stale = [r for r in rows if is_stale(r)]
    ids = sorted({r["goal"] for r in stale})
    nodeids = {gid: n for gid in ids if (n := _nodeid(seed, gid))}
    here = _classify(ROOT, nodeids)
    out: Dict[str, Any] = {}
    need: Dict[str, List[str]] = {}
    for gid in ids:
        status, scan = here.get(gid, [None, None])
        out[gid] = {"nodeid": nodeids.get(gid), "status": status, "seed": seed.get(gid), "scan": scan,
                    "scan_tree": "base" if scan else None}
        if not scan and gid in nodeids:
            last = [r["ts"] for r in stale if r["goal"] == gid][-1]
            sha = _git("log", "-1", "--format=%H", f"--before={_iso(last)}", "HEAD", "--").strip()
            need.setdefault(sha, []).append(gid)
    for sha, gids in need.items():
        wt = Path(tempfile.mkdtemp(prefix="b15host_")) / "t"
        subprocess.run(["git", "-C", str(ROOT), "worktree", "add", "-q", "--detach", str(wt), sha], capture_output=True)
        try:
            got = _classify(wt, {g: nodeids[g] for g in gids})
        finally:
            subprocess.run(["git", "-C", str(ROOT), "worktree", "remove", "--force", str(wt)], capture_output=True)
        for gid in gids:
            status, scan = got.get(gid, [None, None])
            if scan:
                out[gid].update({"scan": scan, "scan_tree": sha[:10], "status_host": status})
    for gid, e in out.items():
        s = e.get("seed") or {}
        if s.get("span") or not e.get("scan"):
            continue
        # no committed prior span: the index entry before the re-scan is reconstructed as a span on the same
        # target in this tree's (pre-leak) file, anchored on the test's assert evidence (flagged)
        sc = e["scan"]
        prior = span_edit.make_span(ROOT, {k: v for k, v in sc.items() if k != "span"}, "",
                                    gs._test_source(ROOT, e["nodeid"]), cap_tokens=gs.reply_max())
        if prior and prior.get("span") and not gs.fits_reply(ROOT, {k: v for k, v in sc.items() if k != "span"}):
            e["prior"] = {"file": prior["file"], "symbol": prior["symbol"], "span": prior["span"]}
            e["prior_reconstructed"] = True
    return {"base": _git("rev-parse", "--short=10", "HEAD").strip(), "goals": out}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--build-fixture", action="store_true")
    a = ap.parse_args(argv)
    rows = rows_with_notes()
    if a.build_fixture:
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(build_fixture(rows), indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {FIXTURE.relative_to(ROOT)}")
        return 0
    goals = json.loads(FIXTURE.read_text(encoding="utf-8"))["goals"]
    rep = replay(rows, goals, a.ref)
    summary = {k: v for k, v in rep.items() if k != "rows"}
    print(json.dumps(summary, indent=1, default=dict))
    if a.out:
        Path(a.out).write_text(json.dumps(rep, indent=1, default=dict) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
