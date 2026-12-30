"""Re-audit retained `ether keep:` commits with the Batch 31 refactor guard.

Usage: python scripts/keep_audit_refactor.py [since-rev] [--json] [--ledger]
--ledger writes the rejected edits (goal ids, files, changed functions) to config/repair_ledger.json,
which core/agent/repair_ledger.py uses to keep repaired functions from being re-broken.
Prints, per kept commit, whether the behaviour-preservation guard would reject it.
Read-only: never edits files.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.agent import refactor_guard  # noqa: E402


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout


def _goal_from_subject(subject: str) -> Dict[str, Any]:
    gid = subject.split("ether keep:", 1)[-1].strip()
    return {"id": gid}


def audit(since: str = "") -> List[Dict[str, Any]]:
    rng = f"{since}..HEAD" if since else "HEAD"
    rows: List[Dict[str, Any]] = []
    log = _git("log", "--format=%H%x09%s", "--grep=ether keep:", rng)
    for line in log.splitlines():
        sha, _, subject = line.partition("\t")
        goal = _goal_from_subject(subject)
        rule = refactor_guard.refactor_goal(goal)
        files = [f for f in _git("diff-tree", "--no-commit-id", "--name-only", "-r", sha).split() if f.endswith(".py")]
        reasons: List[str] = []
        changed: List[str] = []
        for rel in files:
            before = _git("show", f"{sha}^:{rel}")
            after = _git("show", f"{sha}:{rel}")
            if not before or not after:
                continue
            try:
                t_before, t_after = ast.parse(before), ast.parse(after)
                found = refactor_guard.check(t_before, t_after, goal, rel=rel)
            except SyntaxError:
                continue
            reasons += found
            if found:
                old_f, new_f = refactor_guard.allfuncs(t_before), refactor_guard.allfuncs(t_after)
                for q, node in old_f.items():
                    if isinstance(node, ast.ClassDef):
                        continue
                    if q not in new_f or ast.dump(node) != ast.dump(new_f[q]):
                        changed.append(f"{rel}::{q}")
        date = _git("show", "-s", "--format=%cI", sha).strip()
        rows.append({"sha": sha[:10], "date": date, "goal": goal["id"], "rule": rule, "files": files,
                     "rejected": bool(reasons), "reasons": reasons[:4], "functions": changed})
    return rows


def main(argv: List[str]) -> int:
    since = next((a for a in argv if not a.startswith("--")), "")
    rows = audit(since)
    if "--ledger" in argv:
        out = ROOT / "config" / "repair_ledger.json"
        try:  # hand-curated collateral entries survive regeneration
            collateral = json.loads(out.read_text(encoding="utf-8")).get("collateral") or []
        except Exception:
            collateral = []
        doc = {"_doc": "Batch 31: retained ETHER edits that the refactor guard rejects and that were restored "
                       "by hand. core/agent/repair_ledger.py blocks lint/type goals on these functions and "
                       "drops these edits from the exemplar memory. Regenerate with "
                       "scripts/keep_audit_refactor.py <since> --ledger.",
               "entries": [{k: r[k] for k in ("sha", "date", "goal", "rule", "functions", "reasons")}
                           for r in rows if r["rejected"]],
               "collateral": collateral}
        out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {len(doc['entries'])} entries to {out.relative_to(ROOT)}")
        return 0
    if "--json" in argv:
        print(json.dumps(rows, indent=1))
    else:
        for r in rows:
            print(("REJECT " if r["rejected"] else "ok     ") + r["sha"], r["goal"], "|", "; ".join(r["reasons"])[:200])
        print(f"{sum(r['rejected'] for r in rows)}/{len(rows)} retained edits rejected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
