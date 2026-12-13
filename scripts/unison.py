"""One read model for the Matrix face and host status. Writes nothing."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
MAX_AGE_S = 6 * 3600


def _root() -> Path:
    env = os.environ.get("ETHER_ROOT")
    if env:
        return Path(env).resolve()
    return ROOT


def _read(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _stale(ts: str) -> bool:
    if not ts:
        return True
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds() > MAX_AGE_S


def _read_list(path: Path) -> list:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def snapshot() -> Dict[str, Any]:
    """One read-only view for the Matrix face and the host window."""
    root = _root()
    alive = _read(root / "artifacts" / "app_alive.json")
    evolve = _read(root / "artifacts" / "evolve.json")
    skills = {}
    if isinstance(evolve, dict):
        skills = evolve.get("skills", {})
    auditor = {}
    if isinstance(skills, dict):
        auditor = skills.get("super-auditor", {})
    goal = ""
    if isinstance(evolve, dict):
        goal = str(evolve.get("goal", ""))
    ts = ""
    if isinstance(alive, dict):
        ts = str(alive.get("ts") or "")
    stale = _stale(ts)
    gaps = []
    if isinstance(auditor, dict):
        gaps = [str(g) for g in auditor.get("gaps", [])]
    if stale and "app_alive_stale" not in gaps:
        gaps.append("app_alive_stale")
    learn = {}
    if isinstance(skills, dict):
        learn = skills.get("learn", {})
    live = _read(root / "artifacts" / "live_edit_tx.json")
    growth = _read(root / "artifacts" / "growth.json")
    fail = _read(root / "artifacts" / "repo_fail.json")
    runtime = _read(root / "artifacts" / "runtime.json")
    sota = _read(root / "artifacts" / "sota.json")
    sota_last = {}
    if isinstance(sota, dict):
        sota_last = sota.get("last", {})
    host = _read(root / "artifacts" / "host_main.json")
    trace = {}
    if isinstance(fail, dict):
        trace = fail.get("trace", {})
    last = {}
    if isinstance(runtime, dict):
        last = runtime.get("last", {})
    run_row = {}
    if isinstance(host, dict):
        run_row = host.get("runtime", {})
    goals = []
    if isinstance(runtime, dict):
        goals = [str(item) for item in runtime.get("goals", [])]
    queue: list = []
    current = None
    try:
        from core.kernel.self_grow import QUEUE, next_real
        queue = [str(item.get("id")) for item in QUEUE]
        current = next_real(root)
    except Exception:
        current = None
    task = str(last.get("goal") or run_row.get("goal") or (current or {}).get("id") or live.get("task") or "")
    file = str(last.get("file") or run_row.get("file") or live.get("file") or trace.get("read_path") or "")
    honest = bool(run_row.get("honest") or last.get("kept") or live.get("honest"))
    return {
        "face": "matrix",
        "hands": "runtime",
        "writer": "runtime",
        "mutates": False,
        "ports": {"watch": 7843, "retired": 8787},
        "app_alive_ts": ts or None,
        "ollama": bool(alive.get("ollama")),
        "stale": stale,
        "goal": task or goal.get("id"),
        "generation": evolve.get("generation"),
        "walk_ok": evolve.get("walk_ok"),
        "gaps": gaps,
        "learn": learn.get("kind"),
        "task": task,
        "honest": honest,
        "file": file,
        "assertion": str(trace.get("assertion") or "")[:180],
        "growth_done": goals or [str(item) for item in (growth.get("done") or [])],
        "growth_queue": goals or queue,
        "lessons": [str(item) for item in (runtime.get("lessons") or [])][-4:],
        "sota_goal": str(sota_last.get("goal") or ""),
        "sota_kept": bool(sota_last.get("kept")),
        "sota_goals": [str(item) for item in (sota.get("goals") or [])],
        "env_kept": int((_read(root / "artifacts" / "env.json") or {}).get("kept") or 0),
        "env_disk": (_read(root / "artifacts" / "env.json") or {}).get("disk_free_gb"),
        "env_history": _read_list(root / "artifacts" / "env_history.json"),
        "skills": _model_skills(),
        "learning": learning_view(root),
        "health": health_view(root),
        "capabilities": capabilities(),
    }


def _model_skills() -> list:
    """What a model reply can actually call (batch 9: read-only)."""
    try:
        from core.agent.skills import MODEL_SKILLS
        return list(MODEL_SKILLS)
    except Exception:
        return []


def learning_view(root: Path) -> Dict[str, Any]:
    """Batch 9 (audit W19): the Face reads learning_summary.json. Counts only, no prompts or diffs."""
    ls = _read(root / "artifacts" / "learning_summary.json")
    if not ls:
        return {"present": False}
    m = {}
    arms_in = {}
    bandit = {}
    gen = ""
    schema = None
    real_queue = None
    exemplars = None
    attempts = 0
    kept = 0
    kept_per_attempt = 0.0
    kept_per_gpu_hour = 0.0
    revert_rate = 0.0
    dup_share = 0.0
    filler_rate = 0.0
    regressions_caught = 0
    if isinstance(ls, dict):
        m = ls.get("metrics") or {}
        arms_in = ls.get("arms") or {}
        bandit = ls.get("bandit") or {}
        gen = str(ls.get("generated") or "")
        schema = ls.get("schema")
        real_queue = ls.get("real_queue")
        exemplars = ls.get("exemplars")
    arms: Dict[str, Dict[str, Any]] = {}
    for kind, cells in arms_in.items():
        if not isinstance(cells, dict):
            continue
        for arm, cell in cells.items():
            if isinstance(cell, dict):
                arms.setdefault(str(kind), {})[str(arm)] = {"pulls": cell.get("pulls"), "pass_rate": cell.get("pass_rate")}
    pulls = [c.get("pulls") or 0 for cs in arms.values() for c in cs.values()]
    if isinstance(m, dict):
        attempts = m.get("attempts") or 0
        kept = m.get("kept") or 0
        kept_per_attempt = m.get("kept_per_attempt") or 0.0
        kept_per_gpu_hour = m.get("kept_per_gpu_hour") or 0.0
        revert_rate = m.get("revert_rate") or 0.0
        dup_share = m.get("dup_share") or 0.0
        filler_rate = m.get("filler_rate") or 0.0
        regressions_caught = m.get("regressions_caught") or 0
    bandit_algo = bandit.get("algo") if isinstance(bandit, dict) else None
    return {
        "present": True,
        "schema": schema,
        "generated": gen or None,
        "stale": _stale(gen),
        "attempts": attempts,
        "kept": kept,
        "kept_per_attempt": kept_per_attempt,
        "kept_per_gpu_hour": kept_per_gpu_hour,
        "revert_rate": revert_rate,
        "dup_share": dup_share,
        "filler_rate": filler_rate,
        "regressions_caught": regressions_caught,
        "arms": arms,
        "top_arm_share": round(max(pulls) / sum(pulls), 3) if pulls and sum(pulls) else None,
        "bandit_algo": bandit_algo,
        "real_queue": real_queue,
        "exemplars": exemplars,
    }


def health_view(root: Path) -> Dict[str, Any]:
    """Batch 9: worst signal from supervisor.json / host_main.json, plus the pull-diverged fix."""
    sup = _read(root / "artifacts" / "supervisor.json")
    host = _read(root / "artifacts" / "host_main.json")
    div = _read(root / "artifacts" / "pull_diverged.json")
    order = {"ok": 0, "degraded": 1, "failing": 2}
    levels = [h for h in (sup.get("health"), host.get("health")) if h in order]
    return {
        "health": max(levels, key=lambda h: order[h]) if levels else "unknown",
        "supervisor": sup.get("health"),
        "host": host.get("health"),
        "worst": sup.get("health_worst") or host.get("health_worst"),
        "pull_failures": sup.get("pull_failures"),
        "pull_fix": div.get("fix") if div else None,
        "supervisor_ts": sup.get("ts"),
        "supervisor_stale": _stale(str(sup.get("ts") or "")) if sup else True,
    }


def capabilities() -> Dict[str, Any]:
    """An honest truth table for the Face (what runs on the live path today)."""
    row: Dict[str, Any] = {"mcp": "built, not on the real path", "lsp": "stub", "swarm": "plan-only (owner decision open)",
                           "web": "absent"}
    try:
        from core.agent import gate_sandbox, planted
        row["gate_sandbox"] = gate_sandbox.enabled()
        row["planted_goals"] = planted.enabled()
        row["live_only_goals"] = planted.live_only()
    except Exception:
        pass
    try:
        from core.agent import exemplars, sampling
        row["exemplars"] = exemplars.mode()
        row["sample_temp"] = sampling.schedule()
    except Exception:
        pass
    return row


def publish_observer() -> Dict[str, Any]:
    """Worker copy of the shared snapshot. Does not write app_alive."""
    row = snapshot()
    path = _root() / "artifacts" / "unison.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    return row


WATCH_HTML = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>ETHER</title>
<style>
:root{color-scheme:dark}
body{margin:0;background:#07080a;color:#d7dbe0;font:15px/1.45 ui-sans-serif,system-ui}
main{max-width:640px;margin:48px auto;padding:0 20px}
h1{font-size:20px;margin:0 0 8px}
p{color:#9aa3ad;margin:0 0 16px}
dl{display:grid;grid-template-columns:140px 1fr;gap:6px 12px}
dt{color:#8b939c}dd{margin:0}
.bad{color:#ef9f2e}
</style>
</head><body>
<main>
<h1>ETHER</h1>
<p>Matrix watches. The runtime writes. This page does not.</p>
<dl id="rows"></dl>
</main>
<script>
async function tick(){
  const res = await fetch("/status");
  const row = await res.json();
  const keys = ["face","hands","writer","app_alive_ts","stale","ollama","task","honest","kept","file","growth_done","lessons"];
  const root = document.getElementById("rows");
  root.replaceChildren();
  for (const key of keys){
    const dt = document.createElement("dt");
    dt.textContent = key;
    const dd = document.createElement("dd");
    const val = row[key];
    dd.textContent = Array.isArray(val) ? val.join(", ") : String(val ?? "");
    if (key === "stale" && val) dd.className = "bad";
    root.append(dt, dd);
  }
}
tick();
setInterval(tick, 5000);
</script>
</body></html>
"""
