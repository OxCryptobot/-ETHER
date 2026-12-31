"""Batch 31: closed-loop strategy lab (ETHER_STRATEGY_LAB, code default off, host on).

ETHER changes its own behaviour from verified live outcomes, without waiting for a manual batch:

1. One experiment at a time. Batch 30 attribution could not tell which feature helped because every flag was
   switched on together (all 13 flags showed the identical 20/495). The lab runs a single A/B on ONE knob; each
   eligible attempt gets arm A or B by a deterministic hash, so the arms see the same goal mix.
2. The knob is applied for that attempt only (os.environ for the attempt's duration; one attempt at a time, the
   single writer). Only prompt / sampling knobs are allowlisted - never a gate, guard or safety check.
3. Reward = the honest gate's 0/1 keep, minus keeps that the repair ledger later finds harmful (previously kept
   changes are re-checked every pass by core/agent/repair_ledger.reaudit), so a strategy cannot win by
   producing edits that pass tests but break behaviour.
4. Decision by Beta posteriors (learn_stats.p_better): P(B > A) >= ETHER_LAB_P (0.95) with >= ETHER_LAB_MIN_N
   attempts per arm promotes B; <= 1 - P keeps A; ETHER_LAB_MAX_N attempts without a verdict keeps A.
5. Watch + rollback: after a promotion the next ETHER_LAB_MIN_N attempts run under the promoted value; if their
   keep rate is credibly worse than the losing arm's (P >= ETHER_LAB_P), the promotion is rolled back.
6. The next experiment in the queue starts automatically; finished ones are re-run after ETHER_LAB_RERUN_S.
State: memory/learning/strategy_lab.json (host-local). Report: learning_summary["strategy_lab"].
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

STATE = "memory/learning/strategy_lab.json"

# name, env knob, A (current behaviour), B (challenger), routes it applies to, what it tests
EXPERIMENTS: List[Dict[str, Any]] = [
    {"name": "lint_hints", "env": "ETHER_LINT_HINTS", "A": "0", "B": "1", "routes": ["lint", "type_check"],
     "why": "batch 31 rule-specific transformation hints"},
    {"name": "dedup_escalate", "env": "ETHER_DEDUP_ESCALATE", "A": "0", "B": "1",
     "routes": ["lint", "type_check", "fix_test", "test_import"],
     "why": "batch 31 duplicate-reply extra try + temperature escalation"},
    {"name": "type_ast_context", "env": "ETHER_TYPE_AST_CONTEXT", "A": "1", "B": "0", "routes": ["type_check"],
     "why": "batch 28 mypy AST context: does removing it hurt? (never measured alone)"},
    {"name": "localize_error_span", "env": "ETHER_LOCALIZE_ERROR_SPAN", "A": "1", "B": "0",
     "routes": ["lint", "type_check"], "why": "batch 28 error-line localization (never measured alone)"},
    {"name": "dup_avoid_diff", "env": "ETHER_DUP_AVOID_DIFF", "A": "1", "B": "0",
     "routes": ["lint", "type_check", "fix_test"], "why": "batch 28 failed-diff block (never measured alone)"},
    {"name": "escalate_cap", "env": "ETHER_DUP_ESCALATE_MAX", "A": "0.45", "B": "0.3",
     "routes": ["lint", "type_check", "fix_test"], "why": "data showed T=0.0 beats hot temperatures"},
    {"name": "grow_model_exemplars", "env": "ETHER_GROW_MODEL_EXEMPLARS", "A": "0", "B": "1",
     "routes": ["test_growth"], "why": "batch 32 grounded 1-shot test exemplars + surgical assertion repair"},
    {"name": "type_micro_hints", "env": "ETHER_TYPE_MICRO_HINTS", "A": "0", "B": "1",
     "routes": ["type_check"], "why": "batch 32 AST-extracted mypy micro-hints for top failure modes"},
]
ALLOWED_ENV = {e["env"] for e in EXPERIMENTS}

ACTIVE: Dict[str, Any] = {}  # the assignment of the attempt in flight (single writer)


def enabled() -> bool:
    return os.getenv("ETHER_STRATEGY_LAB", "0").strip().lower() in ("1", "on", "true", "yes")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def min_n() -> int:
    return max(5, int(_f("ETHER_LAB_MIN_N", 40)))


def max_n() -> int:
    return max(2 * min_n(), int(_f("ETHER_LAB_MAX_N", 240)))


def p_need() -> float:
    return min(0.99, max(0.6, _f("ETHER_LAB_P", 0.95)))


def rerun_s() -> float:
    return max(0.0, _f("ETHER_LAB_RERUN_S", 14 * 86400))


def sequential_enabled() -> bool:
    """Batch 32 (ETHER_LAB_SEQUENTIAL, code default off, host on): bounded sequential early stopping
    (strong-winner / futility boundaries after seq_min_n per arm) for faster convergence at <= 2.5% FPR."""
    return os.getenv("ETHER_LAB_SEQUENTIAL", "0").strip().lower() in ("1", "on", "true", "yes")


def seq_min_n() -> int:
    return max(5, min(min_n(), int(_f("ETHER_LAB_SEQ_MIN_N", 20))))


def seq_p_win() -> float:
    return min(0.999, max(p_need(), _f("ETHER_LAB_SEQ_P_WIN", 0.985)))


def seq_p_futile() -> float:
    return max(0.001, min(1.0 - p_need(), _f("ETHER_LAB_SEQ_P_FUTILE", 0.025)))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ts(v: Any) -> Optional[float]:
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return None


def load(root: Path) -> Dict[str, Any]:
    p = Path(root) / STATE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("promoted", {})
            data.setdefault("history", [])
            return data
    except Exception:
        pass
    return {"active": None, "promoted": {}, "history": []}


def save(root: Path, data: Dict[str, Any]) -> None:
    p = Path(root) / STATE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def experiment(name: str) -> Optional[Dict[str, Any]]:
    return next((e for e in EXPERIMENTS if e["name"] == name), None)


def route_of(goal: Optional[Dict[str, Any]]) -> str:
    if not isinstance(goal, dict):
        return ""
    try:
        from core.agent import goal_source as gs

        return gs.route_of(goal)
    except Exception:
        return str(goal.get("via") or goal.get("kind") or "")


def arm_for(exp_name: str, goal_id: str, salt: str) -> str:
    h = hashlib.sha1(f"{exp_name}|{goal_id}|{salt}".encode("utf-8")).digest()
    return "A" if h[0] % 2 == 0 else "B"


def assign(root: Path, goal: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The knob values this attempt runs with: {"env": {VAR: value}, "lab": {...trajectory tag...}}."""
    if not enabled() or not isinstance(goal, dict):
        return {}
    data = load(root)
    env: Dict[str, str] = {k: str(v) for k, v in (data.get("promoted") or {}).items() if k in ALLOWED_ENV}
    tag: Dict[str, Any] = {}
    route = route_of(goal)
    act = data.get("active") or {}
    exp = experiment(str(act.get("name") or "")) if act else None
    if exp and route in exp["routes"]:
        phase = str(act.get("phase") or "ab")
        if phase == "ab":
            arm = arm_for(exp["name"], str(goal.get("id") or ""), str(int(time.time() // 600)))
            env[exp["env"]] = str(exp[arm])
            tag = {"exp": exp["name"], "arm": arm, "v": env[exp["env"]]}
        elif phase == "watch":
            tag = {"exp": exp["name"], "arm": "watch", "v": env.get(exp["env"], str(exp["A"]))}
    if tag:
        tag["epoch"] = int(act.get("epoch") or 0)
    return {"env": env, "lab": tag}


@contextlib.contextmanager
def applied(root: Path, goal: Optional[Dict[str, Any]], trace: Optional[Dict[str, Any]]) -> Iterator[Dict[str, Any]]:
    """Run one attempt under the lab's knob values; the previous environment is restored afterwards."""
    a: Dict[str, Any] = {}
    saved: Dict[str, Optional[str]] = {}
    try:
        a = assign(root, goal)
    except Exception:
        a = {}
    try:
        for k, v in (a.get("env") or {}).items():
            saved[k] = os.environ.get(k)
            os.environ[k] = v
        if a.get("lab") and trace is not None:
            trace["lab"] = a["lab"]
        ACTIVE.clear()
        ACTIVE.update(a)
        yield a
    finally:
        for k, old in saved.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old
        ACTIVE.clear()


# ---------------------------------------------------------------- evaluation (every host pass)

def _graded(rows: List[Dict[str, Any]], exp_name: str, epoch: int) -> List[Dict[str, Any]]:
    out = []
    for r in rows:
        lab = r.get("lab") if isinstance(r.get("lab"), dict) else None
        if not lab or lab.get("exp") != exp_name or int(lab.get("epoch") or 0) != epoch:
            continue
        if r.get("kind") not in ("pass", "fail") or r.get("grow_source") == "oracle_synth":
            continue
        out.append(r)
    return out


def _kept(r: Dict[str, Any], harmful: set) -> bool:
    return r.get("kind") == "pass" and r.get("tests_ok") is not False and str(r.get("goal") or "") not in harmful


def stats(rows: List[Dict[str, Any]], harmful: set) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for r in rows:
        arm = str((r.get("lab") or {}).get("arm") or "?")
        b = out.setdefault(arm, {"n": 0, "kept": 0, "harmful": 0})
        b["n"] += 1
        if _kept(r, harmful):
            b["kept"] += 1
        elif r.get("kind") == "pass" and str(r.get("goal") or "") in harmful:
            b["harmful"] += 1
    return out


def _next_experiment(data: Dict[str, Any], now: float) -> Optional[Dict[str, Any]]:
    last_done: Dict[str, float] = {}
    for h in data.get("history") or []:
        t = _ts(h.get("ended"))
        if t is not None:
            last_done[str(h.get("name"))] = max(last_done.get(str(h.get("name")), 0.0), t)
    for e in EXPERIMENTS:
        t = last_done.get(e["name"])
        if t is None or now - t >= rerun_s():
            return e
    return None


def _start(data: Dict[str, Any], exp: Dict[str, Any]) -> None:
    data["epoch"] = int(data.get("epoch") or 0) + 1
    data["active"] = {"name": exp["name"], "phase": "ab", "started": _now(), "epoch": data["epoch"]}


def evaluate(root: Path, rows: Optional[List[Dict[str, Any]]] = None, now: Optional[float] = None) -> Dict[str, Any]:
    """Advance the lab one step from live trajectories: conclude / promote / watch / roll back / start next."""
    if not enabled():
        return {"ran": False}
    from core.agent import learn_stats
    from core.agent import repair_ledger

    root = Path(root)
    now = time.time() if now is None else now
    if rows is None:
        from core.agent.outcome import trajectories

        rows = trajectories(root)
    harmful = repair_ledger.harmful_ids(root) if repair_ledger.enabled() else set()
    data = load(root)
    act = data.get("active") or {}
    events: List[str] = []
    exp = experiment(str(act.get("name") or "")) if act else None
    if exp is None:
        nxt = _next_experiment(data, now)
        if nxt is not None:
            _start(data, nxt)
            events.append("start:" + nxt["name"])
        save(root, data)
        return {"ran": True, "events": events, "active": (data.get("active") or {}).get("name")}
    ep = int(act.get("epoch") or 0)
    st = stats(_graded(rows, exp["name"], ep), harmful)
    a, b = st.get("A", {"n": 0, "kept": 0}), st.get("B", {"n": 0, "kept": 0})
    act["arms"] = st
    if act.get("phase") == "ab":
        p = learn_stats.p_better(b["kept"], b["n"], a["kept"], a["n"]) if a["n"] and b["n"] else None
        act["p_b_better"] = p
        verdict = ""
        if p is not None and min(a["n"], b["n"]) >= min_n():
            if p >= p_need():
                verdict = "B"
            elif p <= 1 - p_need():
                verdict = "A"
        elif p is not None and sequential_enabled() and min(a["n"], b["n"]) >= seq_min_n():
            if p >= seq_p_win():
                verdict = "B_early"
            elif p <= seq_p_futile():
                verdict = "A_futile"
        if not verdict and a["n"] + b["n"] >= max_n():
            verdict = "A_inconclusive"
        if verdict:
            win = "B" if verdict in ("B", "B_early") else "A"
            lose = "A" if win == "B" else "B"
            prev = data["promoted"].get(exp["env"])
            data["promoted"][exp["env"]] = str(exp[win])
            act.update({"phase": "watch", "winner": win, "verdict": verdict, "decided": _now(),
                        "loser_rate": [st.get(lose, {}).get("kept", 0), st.get(lose, {}).get("n", 0)],
                        "prev_promoted": prev})
            events.append(f"decide:{exp['name']}={exp[win]} ({verdict}, p={p})")
    elif act.get("phase") == "watch":
        w = st.get("watch", {"n": 0, "kept": 0})
        kl, nl = (act.get("loser_rate") or [0, 0])[:2]
        if w["n"] >= min_n():
            p_worse = learn_stats.p_better(int(kl), int(nl), w["kept"], w["n"]) if nl else None
            act["p_watch_worse"] = p_worse
            rolled = p_worse is not None and p_worse >= p_need() and act.get("verdict") in ("B", "B_early")
            if rolled:
                prev = act.get("prev_promoted")
                if prev is None:
                    data["promoted"].pop(exp["env"], None)
                else:
                    data["promoted"][exp["env"]] = prev
                events.append(f"rollback:{exp['name']} (p_worse={p_worse})")
            hist = {k: act.get(k) for k in ("name", "started", "decided", "verdict", "winner", "p_b_better",
                                            "p_watch_worse", "arms", "epoch")}
            hist.update({"ended": _now(), "rolled_back": bool(rolled),
                         "value": data["promoted"].get(exp["env"])})
            data["history"] = (list(data.get("history") or []) + [hist])[-60:]
            data["active"] = None
            nxt = _next_experiment(data, now)
            if nxt is not None:
                _start(data, nxt)
                events.append("start:" + nxt["name"])
    if data.get("active") is act:
        data["active"] = act
    data["evaluated"] = _now()
    save(root, data)
    return {"ran": True, "events": events, "active": (data.get("active") or {}).get("name"),
            "phase": (data.get("active") or {}).get("phase")}


def summary(root: Path) -> Dict[str, Any]:
    if not enabled():
        return {"on": False}
    data = load(root)
    act = data.get("active") or {}
    return {"on": True, "active": {k: act.get(k) for k in ("name", "phase", "arms", "p_b_better", "winner",
                                                           "p_watch_worse", "started", "epoch")} if act else None,
            "promoted": data.get("promoted") or {},
            "history": [{k: h.get(k) for k in ("name", "verdict", "value", "rolled_back", "arms", "ended")}
                        for h in (data.get("history") or [])[-8:]]}
